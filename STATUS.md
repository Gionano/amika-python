# Migration status

Updated 2026-12-29 (Asia/Jakarta).

**[Amika 0.1.24](#prototype-0124) is live on the R2 prototype channel.**
Install [0.1.23](#prototype-0123) manually to test **Settings → Updates**.
The signed public download passed pause, resume and installer verification.
A registered desktop upgrade and relaunch still need testing. See the
[updater guide](docs/native-updates.md) and the [0.1.22 checkpoint](#prototype-0122)
for prior Chat and tray work.

Current character scope: **Witch only**. Other character models and the Hiyori
default candidate are retired. Earlier multi-character measurements below remain
historical evidence. The Witch-only checkpoint precedes the latest engine work.

## Initial Git history on 2026-11-27

- The initial import on `codex/python-migration` groups source, tests, packaging,
  and documentation into Conventional Commits. The commit dates use recorded
  milestones or file creation dates from November 13–27 in Asia/Jakarta. The
  commits contain the working files available on November 27, including edits
  made after a file's initial milestone. The launcher wiring arrives near the
  end of the import.
- The private `Gionano/amika-python` repository is configured as `origin`.
  The working copy of `Gionano/amika-releases` has its README and GitHub bug
  report form on `main`. The commits in both repositories are local.
- Ruff passed on the archived source tree. Focused pytest verification of
  core services, providers, voice activity, Witch policy, the production probe,
  and BGE installation reported **120 passed, 2 failed, 1 teardown error**.
  The production probe fixture supplies a filename rejected by Witch policy.
  BGE upgrade cancellation returned `cleanup_pending` and retained a process
  owner in teardown. A full working-copy run overlapped subsequent tray edits.

## Recovered baseline and Git audit

- Recovered the accepted plan from chat `01a1d40a-8482-7da1-88ec-c5a115e34d21` and implementation history from `01a1d427-dfd5-7132-99d3-07e634796a00`. The latter ended with a Codex encrypted-content error after writing substantial implementation; this file had remained at its initial state.
- At the recovered baseline, `codex/python-migration` had no commits, no tracked or staged files, 230 untracked files, and no configured remote. The continuation began with 74 untracked files. An ordinary `git diff` was empty because the files had never been staged. No commit or Git reset was performed at that checkpoint.
- Existing deliverables include the Python 3.11 environment, native setup/overlay, core worker/lifecycle, settings schemas and atomic DPAPI transactions/recovery, five provider adapters, audio probes, migration helpers, 298-file parity inventory, and prototype packaging. These are partial ports and development evidence.
- `../my waipu` remains read-only. The latest audit differs from its retained 298-file baseline: **299 files**, added `server/tests/bootstrap.test.js`, changed `src/bootstrap.js`, unchanged HEAD and changed Git status. The baseline was preserved; no reference application/tests were executed or reference files modified here. Its historical managed ComfyUI idle-stop failure is separate from this migration.
- Development data, reports, native fixtures, caches, and bundle output use ignored repository paths; the PAP section records one failed-test path exception and its blocked cleanup. No configured live provider was contacted, microphone recorded, optional model installed, or private avatar bundled.
- `<openamika-ref>` is now an explicitly requested supplementary read-only reference. The latest replacement repository instructions retain Python-authored runtime and native UI; the proposed Cubism.js renderer switch was not implemented. Neither reference application was run, and no existing user state or private assets were imported.
- The most recent overall scope estimate was **about 85% (81–89% range)**, recorded before the later desktop controls and physical Vision checks below. Packaged BGE CPU diagnostic installation, reopen, and same-catalog binary replacement passed. ComfyUI Setup and PAP integration passed fixtures. Existing ComfyUI assets passed real Qwen generation, external and managed PAP restart recovery, and prompt-scoped cancellation. Native Setup review passed for the schema-4 candidate. BGE default catalog acceptance, real ComfyUI Setup installation and reopen, remaining physical device checks, distribution provenance and clean Windows release acceptance remain open.

## Completed in this continuation

- Added a Python WASAPI PCM sink, controller/process boundary, and Qt player. Successful acknowledgment requires the same stream's native clock to cover all PCM including pauses, empty endpoint padding, native cleanup, and confirmed child exit. Cancellation/mute fence stale results and block replacement while a previous child remains alive. Segments are prebuffered and bounded to 30 seconds; streaming refill is not implemented.
- Added source and frozen `--audio-playback-probe`, with silent output only, explicit reports, and bounded cleanup. Frozen entrypoints dispatch multiprocessing workers before GUI initialization. The Qt-only player continues to reject unverified hardware drain.
- Added same-window model switching with validation, SDK consistency checks for switched candidates, rollback on recoverable preparation/load failures, and explicit resource/shutdown evidence. Adopted public `LoadFromJsonString` with immutable validated JSON and the correct asset root, avoiding the path loader's known abort branch. Legacy unvalidated model paths and nonfinite metadata are rejected. Arbitrary malformed native assets still require a stronger isolation strategy.
- Fixed late provider output escaping expired first-byte, idle, or total deadlines. Four deterministic regressions reproduced the original failures; late responses are rejected and closed.
- Fixed prototype packaging: isolated the build DLL search PATH to prevent incompatible editor/Poppler ICU collection; collected required Cubism FrameworkShaders; included project notices; and handled normal PyInstaller stderr correctly in Windows PowerShell. Bundle inspection now catches incompatible ICU exports and missing shader resources. Both checks rejected the broken bundles before the fixes.
- Updated rendering/audio/provider documentation and acceptance boundaries. The checked binding still lacks public drawable/Core controls required for full parity; torso physics weighting is a load-time preprocessing requirement.
- Implemented reference torso physics preprocessing from validated JSON snapshots: selected existing body outputs receive the 0.35 weight transform with the reference finite-value/clamp rules. Only derived physics JSON enters an owned cache lease; selected source assets stay read-only. Witch uses three body parameters, while IceGirl requires no transform.
- Added owned-process native headless preflight using public string loading, SDK consistency, and parameter scanning. Bounded JSON IPC, cancellation fencing, child exit, and handle cleanup are checked before readiness. A changed model snapshot is checked again and must retain the same parameter catalogue. This earlier preflight-only checkpoint is superseded by the full snapshots and isolated renderer children below.
- Integrated asynchronous preparation into setup Test Avatar, `--avatar`, and the switching probe. The active avatar survives candidate preparation failures; generations fence stale callbacks. Native windows retain generated leases until cleanup, including post-adoption switch exceptions and swallowed cleanup-status failures. Setup closes/cancels without joining workers on an interactive GUI slot.
- Used multiple subagents for loading, process ownership, probe, and setup regressions. Added focused reusable prompts under `.cursor/agents/`; these do not register agents automatically. The saved `docs/cubism-api-audit.md` retains live2d-py 1.0.0: no released update resolves the missing APIs, and reviewed main removes the required string loader. At that checkpoint no official SDK had been acquired; the later authorized acquisition and new Core/GL path are recorded below.
- Resolved the Python avatar filesystem-stall defect with owned `AvatarFileTask` processes for validation, physics preparation, and cleanup. Tiny spawn arguments and timed bounded JSON request/reply sockets prevent blocked bootstrap/partial IPC from stranding controller threads. A predetermined exclusive directory stays owned if preparation is killed before its reply. Success requires child exit plus socket/handle release; unsuccessful cleanup remains reachable for an explicit retry.
- Hardened Windows cache operations with pinned directory ancestry, list-directory access, read-only sharing, and reparse rejection. Native checks denied rename, write access, and junction conversion while allowing child file creation/deletion. Cleanup rejects parent traversal, preserves unrelated files, and never recursively deletes. Per-lease/process locks use remaining budgets and prevent duplicate cleanup workers.
- Added visible cleanup-failure reporting and one explicit retry on the next avatar load, preserving generation fencing. Real spawned fixtures prove validation timeout, partial-preparation cancellation, crash recovery while the parent survives, partial IPC timeout, and large unread request cancellation. The later renderer children isolate final GUI SDK asset reads. This checkpoint did not establish abrupt parent-process recovery; the later crash matrix below does. Full application shutdown remains unaccepted.
- Added private full-asset `SnapshotLease` staging: deterministic flat references, trusted hash manifests, bounded copies, exact metadata/catalogue/physics wire admission, and Windows read/ancestry pins retained through SDK disposal. All supported file references, including motion sounds, are rewritten. Bytes are captured during staging, rather than at initial path validation. Cleanup removes only known files; unknown files survive and produce an error.
- Isolated final Qt/codec/SDK/GL work in `RendererProcess`. Parent `NativeAvatarProxy` contains bounded images/reports and commands. Candidates render transparent and mouse-disabled, then require a matching activation acknowledgment after another successful frame before retiring the old child. Terminal events beat queued readiness/activation; stale generations and rejected expression acknowledgments cannot commit. Production switching uses separate renderer processes; direct `AvatarOverlay` remains historical synchronous feasibility code.
- Corrected two real-model staging defects: Witch requires 96 Mi texture pixels, so the aggregate bound is now 128 Mi (8192 per dimension, 128 MiB/file, 512 MiB total remain). Sorting model JSON fields triggered an actual pinned SDK access violation; source-order serialization of model/physics JSON fixes it. Exact wire admission preserves that order, and socket resets now retain observed native-crash codes.
- Added full bounded PNG/JPEG decoding in the pinned renderer child before SDK creation. A valid-header/CRC PNG with invalid compressed data was initially silently accepted by the native binding; the corrected child rejects it as `invalid_texture` while the old avatar continues rendering. Rejection and graceful cleanup have actual source-host evidence below.
- Preserved native cleanup errors and missing close proof across retired children. Close drains queued final evidence before releasing a stopped process; failed/closed batches admit cleanup flags before synchronous failure callbacks. Frozen smoke results refresh and check post-shutdown flags. Merely stopped processes do not establish graceful native cleanup.
- Completed the read-only original-code audit in `docs/reference-native-contracts.md`. Independent motion ownership, evaluated drawable opacity/visibility, standalone Core updates, and renderer-state equivalence remain real port requirements. SDK-owned draw sorting means a missing render-order getter alone is not an authored-port blocker. Original browser AEC requests and synthetic RMS tests do not establish physical speaker/microphone acceptance.
- Integrated Windows Job Object lifetime protection before all avatar/audio worker launches and before GUI startup. Its sole non-inheritable handle remains in the primary process until exit; Windows terminates surviving descendants on parent death. Failure prevents spawn. Real crash tests also stopped grandchildren while preserving an unrelated process. No PID-only orphan killing or manual job-handle close is used.
- Added durable DPAPI CurrentUser snapshot-owner journals before exclusive mkdir, followed by chained directory/file identity claims before each output's first byte. Production owner identity is derived from the actual spawning process, including creation time. Required journals travel with cleanup leases; missing/corrupt markers preserve existing data. Startup recovery runs only in a bounded owned file worker over the explicitly selected cache. Live/unknown owners, unsigned data, replacement identities, reparse nodes and hardlinks survive. Cleanup pre-admits and pins the whole catalogue, never recursively deletes, and removes the journal only after the directory is gone.
- Added explicit source/frozen crash diagnostics for bootstrap, interrupted one-MiB copy, and activated Witch rendering. All **12 stage/method/runtime combinations** passed: children stopped, dead snapshots recovered, live/unsigned fixtures and unrelated processes preserved, and observation handles closed. Abrupt death does not establish graceful native disposal. Diagnostic readers handle Windows sharing conflicts; exclusive report writes prevent partial JSON admission. Frozen diagnostics now derive containment from the checked `dist/Amika/Amika.exe` layout rather than its bundled source path.
- Verified eight alternating Witch/IceGirl replacements with fresh isolated renderer/GL contexts, expression acknowledgment, alpha samples, graceful final native/worker shutdown, and an empty cache. The rebuilt frozen prototype also passes normal startup and silent WASAPI checks. Real GPU driver reset, physical suspend/resume, complete feature lifecycle, and release acceptance remain separate gates.
- Added renderer context-loss detection before SDK/GL operations and a Qt context-destruction hook. SDK cleanup runs while the context remains usable; already-invalid contexts retain unconfirmed ownership and cleanup evidence. The avatar session permits one automatic recovery per explicit selection, requires old child/window/SDK/pin close proof, revalidates and stages a fresh snapshot, preserves geometry, and fences stale generations. Failed cleanup prevents automatic replacement; setup retry waits for a still-running retired child.
- Added a retained native Windows power-event filter with fixed-size readable MSG admission, queued Qt-thread delivery, duplicate suppression, and safe unregister. Suspend closes/cancels owned avatar work; resume waits for confirmed cleanup before rebuilding the selected model. The diagnostic performs actual controlled Qt context teardown and injects power notifications; it does not reset the GPU driver or suspend Windows.
- Added source/frozen `--avatar-lifecycle-probe` and source wrapper, bounded diagnostic timeouts, lifecycle reports, and repository `.local` report containment. Source and frozen Witch and IceGirl each pass two controlled teardown/recovery plus injected suspend/resume cycles with preserved geometry and native/worker cleanup. Three source and three frozen startup/shutdown cycles also pass. Physical driver-reset and suspend/resume acceptance remain false.
- Added shared source/frozen audio capture preparation with an explicitly selected, bounded nonempty PCM16 WAV, an exclusive new WAV destination inside selected repository `.local` storage, and no fallback tone. Preparation validates without device access, output creation, or playback. The user selected **Prepare the test only**; only a nonplayed synthetic fixture was used. Source/frozen physical-capture entrypoints exist for a later explicitly authorized check; physical AEC, speech quality, interruption, mute and device switching remain unaccepted.
- Replaced blocking capture-worker Pipe receives with bounded controller-thread/socket IPC. Startup, partial messages, cancellation, native crashes and cleanup failures have deterministic coverage. Success requires child exit and released handles/sockets; failed worker/output cleanup remains owned for explicit retry. No microphone recording or speech playback was performed.
- Added anonymous Qt monitor inventory, bounded logical placement on negative/mixed-scale monitor fixtures, unscaled framebuffer/DPR checks, and retained queued screen-change subscriptions. Monitor names/serials are absent. The actual host exposes one 1920x1080 monitor, available area `[0, 0, 1920, 1032]`, DPR 1.0; simulated ratios do not establish mixed-DPI acceptance.
- Added native-client-coordinate GDI crop sampling and current-process HWND affinity validation, with checked handle release, retained cleanup failures and same-thread release retry. The explicit avatar display diagnostic runs inside the supervised renderer over its own opaque background: backplate-only baseline, visible unprotected avatar, then excluded avatar. It returns pixel counts and framebuffer metadata, saves no desktop pixels, restores production affinity/geometry/opacity, and refuses pass evidence after cleanup failure. Authenticated diagnostic acknowledgments require owned IDs, frozen geometry and newer clean frames; stale/terminal events cannot commit.
- Added source/frozen `--display-doctor`, `--avatar-display-probe`, selected anonymous monitor indices, and optional 0..300-second passive screen/power observation. The observer never initiates GPU reset, sleep, display reconfiguration or audio capture. Native notifications/recovered frames are recorded separately from physical acceptance. Source and frozen Witch and IceGirl pass actual GDI exclusion and 420x620 framebuffer checks at DPR 1.0 with clean native/worker shutdown; other capture backends and mixed-DPI hardware remain unaccepted.
- Added an executable public Cubism capability audit and full-renderer contract refusal. Source inspection recognizes the exact pinned extension/public-method fingerprints and records eight API/behavior/distribution blockers. Named methods or serialized pass booleans cannot substitute for same-model frame semantics. No supported local replacement resolves the missing APIs; no SDK was downloaded or terms accepted. `--cubism-audit` creates no model or SDK/GL session.
- Rebuilt the prototype and verified frozen display/Cubism diagnostics, setup, silent WASAPI and audio preparation with Windows-only PATH and removed Python environment variables. Both frozen model crops prove the scoped GDI exclusion path and restored geometry. Frozen Cubism inspection recognizes the same pinned artifact while refusing full parity. Audio preparation creates no recording/output directory; physical AEC remains false. This is development-host evidence, not clean-Windows or release acceptance.

## Phase tracking

| Phase | State | Acceptance still needed |
| --- | --- | --- |
| 1. Native feasibility | Partial; existing probes and new official Core/GL source/frozen same-model frames pass | Production rendering/controller integration and full visual comparison, physical speaker AEC, mixed-DPI/GPU/device behavior, actual capture exclusion |
| 2. Service foundation | Implemented subset; deterministic checks pass | Complete settings/import/schema parity, production lifecycle integration, real-provider compatibility |
| 3. Conversation and audio | Provider/PCM foundation only | Surface/deep streams, tone/reflection/proactive logic, decoding/streaming playback, VAD/STT/TTS integration, physical interruptions/devices |
| 4. Animation and desktop | Isolated renderer/private staging; controlled lifecycle and scoped GDI display checks pass | Authored controller parity, full imports, real driver reset/system sleep, mixed-DPI hardware/other capture backends, full lifecycle, tray/shortcuts/PAP popup |
| 5. Vision, memory, PAP | Pending | Presence/freshness, acknowledged evidence/retrieval/deletion, image jobs/quotas, safe setup and engine ownership |
| 6. Native setup GUI | Persisted language/avatar/chat slice | Complete wizard and optional features, Settings/monitor, live language changes, cancel/resume/retry |
| 7. Windows release | Local directory prototype verified | Approved assets/notices, installer compilation, full feature parity, clean-machine install/start/upgrade/uninstall |

## Verification on 2026-11-13

| Command / check | Observed result and scope |
| --- | --- |
| `.venv/Scripts/python.exe -m pytest -q --basetemp .local/pytest-native-display-final` | **1,081 passed, 2 skipped**, 59.07 s. Previous checkpoints: 737, 674 and 586 passed/2 skipped; recovered baseline: 126 passed/1 skipped. Model and recovery symlink cases lack host permission. No real providers or microphone capture in automated fixtures. Deterministic/Windows pin/Qt codec fixtures remain separate from actual native rendering/audio/display probes. |
| `.venv/Scripts/python.exe -m ruff check src tests scripts packaging/entrypoint.py` | Passed after lifecycle/capture implementation and the final prototype build. |
| Source `--display-doctor` and `--cubism-audit` | Exit 0. Display inventory: one monitor, DPR 1.0, no mixed-scale hardware; `.local/native-audit/display-inventory.json`. Cubism public inspection recognizes pinned 1.0.0/5-r.5 and exact native/public fingerprints; all full-renderer/API/behavior/distribution acceptance remains false. `.local/native-audit/cubism-launcher-source.json`. The strict script `scripts/audit_cubism.py --require-renderer-contract` intentionally exits 2. No model/device opened by the audit. |
| Source `--avatar-display-probe --avatar <Witch/IceGirl> --data-dir <isolated .local> --report <.local JSON>` | Both exit 0 with genuine desktop GDI sampling of the owned backplate/avatar crop. Background pixels baseline/unprotected/excluded: Witch **260,400 / 164,561 / 260,400**, IceGirl **260,400 / 186,195 / 260,400** out of **260,400**. Both 420x620 physical framebuffers match logical size at DPR 1.0; affinity/geometry restored, workers stopped, no native cleanup errors or saved desktop pixels. `.local/native-audit/display-source-witch.json`, `display-source-icegirl.json`. IceGirl's two-second passive observation saw no power/screen events; physical sleep/reset/AEC and mixed-DPI/all-backend flags remain false. First Witch success is preserved separately in `display-source-witch-first.json`. |
| Rebuilt frozen `--avatar-display-probe` for Witch and IceGirl | Both exit 0 with Windows-only PATH and removed PYTHONHOME/PYTHONPATH. Background pixels baseline/unprotected/excluded: Witch **260,400 / 164,546 / 260,400**, IceGirl **260,400 / 186,179 / 260,400**, total **260,400**. Actual 420x620 framebuffer dimensions match DPR 1.0; production affinity/geometry and native/worker cleanup pass. `.local/native-audit/display-frozen-witch.json`, `display-frozen-icegirl.json`. IceGirl's two-second passive observation saw no screen/power events. Desktop pixels were not saved; mixed-DPI/all-backend/physical sleep/reset acceptance remains false. |
| Rebuilt frozen display/Cubism doctor, setup, silent audio and preparation | All exit 0 in the same isolated environment. Display doctor reports native Windows Qt, one monitor/DPR 1.0; Cubism identifies pinned artifact/surface with eight unresolved blockers and full contract false. Setup starts/cleans. WASAPI: 4,800 frames, clock 9,600/32,000, padding 0, worker stopped. Audio preparation succeeds without playback/capture/output-save or output storage creation. `.local/native-audit/display-frozen-inventory.json`, `cubism-launcher-frozen.json`, `display-frozen-setup.json`, `display-frozen-silent-audio.json`; `.local/audio-capture-plan/display-frozen-plan.json`. Physical AEC remains false. |
| Display checkpoint Git/reference/build audit | Branch `codex/python-migration`, 0 commits/tracked/staged, 142 untracked, no remotes; `.local/native-audit/display-git-counts.json`. Recorded 298-file reference unchanged; `display-reference-inventory.json`. Prototype build and bundle audit pass; `.local/build-native-display.log`. Release remains unaccepted. |
| Source `scripts/probe_avatar_lifecycle.py --model <Witch/IceGirl> --data-dir <isolated .local> --report <.local JSON> --cycles 2` | Both exit 0: two actual controlled Qt context teardowns/recoveries and two injected suspend/resume rebuilds each; geometry `[750, 206, 420, 620]` preserved, body axes 3/0, old window/SDK/pins released, workers stopped. `.local/native-audit/lifecycle-source.json`, `lifecycle-icegirl.json`. No real driver reset or Windows sleep; both physical acceptance flags false. |
| Frozen `--avatar-lifecycle-probe --avatar <Witch/IceGirl> --data-dir <isolated .local> --report <.local JSON>` | Both exit 0: two controlled teardown/recovery and injected suspend/resume cycles each, geometry `[750, 206, 420, 620]` and body axes 3/0 preserved, old window/SDK/pins released, workers stopped, no native cleanup errors. `.local/native-audit/lifecycle-frozen-witch.json`, `lifecycle-frozen-icegirl.json`. Windows-only PATH, no PYTHONHOME/PYTHONPATH. Physical sleep and driver-reset flags remain false. |
| Three source and three frozen Witch startup/shutdown checks, `--avatar <Witch> --data-dir <isolated .local> --smoke-test 600 --report <.local JSON>` | All exit 0: source frames **39 / 41 / 40**, frozen **38 / 39 / 39**; window/SDK/pin close proof and stopped owned workers. `.local/native-audit/restart-source-1.json` through `restart-source-3.json`, `restart-frozen-1.json` through `restart-frozen-3.json`. Frozen environment excludes developer PATH/Python variables. This checks the current avatar prototype, not full application feature lifecycle. |
| Source and frozen `--prepare-audio-capture --playback .local/audio-capture-plan/synthetic-fixture.wav --output <selected .local data>/processed.wav --capture-seconds 10 --data-dir <selected .local data> --report <.local JSON>` | Both exit 0, `prepared: true`; capture/playback/output-save and physical AEC/gate flags false. No output WAV or output storage directory created. `.local/audio-capture-plan/source-plan.json`, `frozen-plan.json`. The fixture is synthetic and was not played; no acoustic acceptance. Frozen PATH contains only Windows directories, with Python environment variables removed. |
| Rebuilt lifecycle prototype and bundle audit | Build exit 0; bundle valid, no failures, release unaccepted. `.local/build-native-lifecycle.log`, `.local/final-audit/bundle.json`. Frozen doctor exits 0 with Windows-only PATH and no Python environment variables; `.local/native-audit/lifecycle-frozen-doctor.json`. |
| Rebuilt lifecycle frozen setup and silent WASAPI sanity | Both exit 0 with Windows-only PATH and no Python environment variables. Setup starts and owned workers stop. Silent playback covers **4,800 frames**, a **200 ms** final pause, clock **9,600/32,000**, padding **0**, native drain and stopped worker. No microphone or speech; physical AEC false. `.local/native-audit/lifecycle-frozen-setup.json`, `lifecycle-frozen-audio.json`. |
| Read-only Git/reference audit | 0 commits/tracked/staged, 128 untracked files, branch `codex/python-migration`, no remotes. Recorded 298-file reference inventory unchanged. `.local/final-audit/git-counts.json`, `reference-inventory.json`. |
| Provider subset | 32 passed; fragmented streams, deadlines, cancellation/late cleanup, origin/secret isolation and adapter fixtures. |
| Avatar coverage in full suite | Historical filesystem checkpoint: 160 passed, 1 skipped. Current coverage additionally includes full snapshot/wire admission, renderer IPC/deadlines/codecs/pin lifetime, proxy activation/expressions/queued close evidence, candidate rollback, and retained historical cleanup failures. Setup GUI separately: 11 fixtures. |
| WASAPI subset | 30 passed; same-stream clock/padding, final pause, cancellation, stale callbacks, cleanup and unreaped-child handling. |
| `scripts/probe_live2d.py --model <Witch> --switch-model <IceGirl> --switch-model <Witch> --seconds 4 ...` | Real host: 238 / 251 / 251 frames, 740 total; transparent/opaque/partial alpha for each selection; both switches and final cleanup succeeded. No full animation/DPI acceptance. |
| Async switching probe with `--data-dir .local/native-audit/async-data` | Real host: **236 / 251 / 251 measured frames**; selected body parameter counts **3 / 0 / 3**. Transparent/opaque/partial alpha, IceGirl expression, both switches, window/SDK release, and owned worker shutdown passed. Derived physics cache empty afterward. |
| Owned filesystem switching probe with `--data-dir .local/native-audit/file-worker-data` | Real host: **238 / 251 / 251 measured frames**, body parameters **3 / 0 / 3**. Alpha samples, expression, switches, SDK/window release, and worker cleanup passed; cache empty afterward. Final Witch framebuffer visually inspected. |
| Headless native preflight probes | Real Witch: 279 parameters; IceGirl: 246. Workers stopped. Malformed MOC rejected while parent survived. Reports: `.local/native-audit/preflight-source.json`, `preflight-malformed.json`. No Qt/OpenGL/texture decoding in this check. |
| Safe string-loader probes | Real Witch: 116 frames, clean shutdown. Native invalid-MOC fixture raised `ValueError` and process survived. |
| `-m amika --audio-playback-probe` and frozen equivalent | Source and frozen: 4,800 frames including 200 ms final pause; clock position/frequency 9,600/32,000; padding 0; worker stopped. Silent output only; **physical AEC remains false**. |
| `./scripts/build_prototype.ps1` and `scripts/check_bundle.py dist/Amika` | Owned-filesystem directory bundle built and audit passed. Foreign ICU excluded; SDK shader resources included. Build log: `.local/build-file-worker.log`; previous checkpoints `.local/build-async-avatar.log`, `.local/build-continuation-final.log`. |
| Frozen `--doctor`, isolated setup `--smoke-test 1500`, and Witch `--smoke-test 1800` | All exit 0 with PATH restricted to Windows directories and Python environment variables removed. Python 3.11.15 x64 is frozen; setup opens; avatar renders **108 frames** without reported rendering/resource error. This host is not a clean Windows machine. |
| Rebuilt frozen async startup, same isolated environment | Doctor, setup, Witch avatar, and silent WASAPI all exit 0. Avatar renders **100 frames**, prepares 3 body parameters, and confirms worker shutdown; derived cache empty. WASAPI: 4,800 frames, 200 ms final pause, 9,600/32,000 clock position/frequency, padding 0, worker stopped. Physical AEC remains false. |
| Rebuilt frozen filesystem-worker startup, same isolated environment | Doctor, setup, Witch avatar, and silent WASAPI all exit 0. Avatar renders **101 frames**, prepares 3 body parameters, and confirms owned worker shutdown; cache empty. Silent WASAPI drain/clock/padding/cleanup pass; physical AEC remains false. |
| Full snapshot/isolated renderer source switching | Witch -> IceGirl -> Witch: **242 / 254 / 243 frames**, 3 / 0 / 3 body axes. Geometry preserved at `[750, 206, 420, 620]`; alpha/expression/switches, window/SDK/pin/worker cleanup passed, cache empty. `isolated_process_switch_verified: true`; same-process switching false for this production path. `.local/native-audit/isolated-switch.json` and ignored screenshot. |
| `scripts/probe_avatar_isolation.py --model <Witch> ...` | Actual source probe exit 0: valid-header/CRC invalid-compressed PNG rejected as `invalid_texture` before activation. Old renderer retained/visible, frames **32 -> 170 -> 233**, parent timers continued. Candidate stopped, both native/pin closes clean, owned workers stopped, no snapshot dirs, fixture removed, source MOC unchanged. `.local/native-audit/isolation-source.json`. |
| Rebuilt isolated-renderer frozen prototype; `scripts/check_bundle.py dist/Amika` | Bundle valid; doctor/setup/avatar/silent-audio all exit 0 with Windows-only PATH and removed Python environment variables. Avatar: **113 frames**, 3 body axes, explicit window/SDK/pin close proof, workers stopped, cache empty. Silent WASAPI: 4,800 frames, 200 ms final pause, clock 9,600/32,000, padding 0, stopped worker; **physical AEC false**. `.local/isolated-frozen-*.json`, `.local/build-isolated-avatar.log`. Development host only; release remains unaccepted. |
| `scripts/probe_parent_crash.py --stage <bootstrap/partial/renderer> --method <terminate/os-exit>`; source and `--executable dist/Amika/Amika.exe` | **12/12 exit 0**. Source observed one child; frozen observed two including worker bootloader descendants. Primary parent and every retained observed child handle signaled exit, while an unrelated process survived. Restart recovered one interrupted/full snapshot (1/7 files) where applicable and preserved one live plus one unsigned fixture; all observer handles closed. Partial readiness followed a claimed 1 MiB write; renderer readiness followed actual activation/frames. Frozen matrix used Windows-only PATH without PYTHONHOME/PYTHONPATH. `.local/native-audit/crash-*.json`; first failed diagnostic attempts are preserved separately with `-first`/unfixed names. |
| Eight alternating source Witch/IceGirl replacements | **94 / 94 / 91 / 96 / 94 / 94 / 91 / 94 / 94 frames**, eight switches verified. Transparent/opaque/partial alpha and expression acknowledgment passed. Fresh child/GL contexts, native/worker close proof, and an empty cache; final Witch framebuffer inspected. `.local/native-audit/crash-repeated-switch.json`, ignored PNG/log. Forced GPU context loss is untested. |
| Rebuilt parent-crash frozen prototype; normal startup/audio | Build and bundle audit pass. Doctor, isolated setup, Witch avatar, and silent WASAPI exit 0 with Windows-only PATH and removed Python environment variables. Avatar: **116 frames**, 3 body axes, explicit SDK/window/pin release, workers stopped, empty cache. Audio: 4,800 frames, final 200 ms pause, clock 9,600/32,000, zero padding, worker stopped; **physical AEC false**. `.local/parent-crash-frozen-*.json`, `.local/build-parent-crash-final.log`. This remains development-host evidence. |
| `scripts/migration_inventory.py --reference '../my waipu' --verify` | `reference_unchanged: true`, 298 files. |

Ignored evidence: `.local/audio-audit/wasapi-source.json`, `.local/wasapi-frozen.json`, `.local/native-audit/switch-probe.json`, `.local/native-audit/snapshot-load-probe.json`, `.local/native-audit/missing-shader-diagnostic.json`, `.local/continuation-frozen-doctor.json`, `.local/continuation-bundle-smoke.json`, and `.local/continuation-frozen-avatar.json`.

New ignored evidence: `.local/native-audit/async-switch-probe.json` and its screenshot,
`.local/async-frozen-doctor.json`, `.local/async-frozen-setup.json`,
`.local/async-frozen-avatar.json`, `.local/async-frozen-audio.json`.

Filesystem-worker evidence: `.local/native-audit/file-worker-switch.json`, its
ignored screenshot/log, `.local/file-worker-frozen-doctor.json`,
`.local/file-worker-frozen-setup.json`, `.local/file-worker-frozen-avatar.json`,
`.local/file-worker-frozen-audio.json`, `.local/build-file-worker.log`.

Latest source/frozen snapshot/renderer evidence is listed in the verification
table above. `docs/reference-native-contracts.md` records the original-code audit;
`docs/native-rendering.md` distinguishes historical direct-overlay and current
isolated-process checks. `docs/native-display.md` records scoped GDI/native
framebuffer evidence and passive hardware observation. Later Core/GL and animation
checkpoints below supersede those historical suite/bundle versions. The current
full suite uses `.local/pytest-animation-verified`.
`.local/native-audit/parent-crash-summary.json` enumerates the 12 successful crash
cases explicitly, excluding the preserved failed diagnostic attempts.

The executable is `dist/Amika/Amika.exe`; keep the whole directory together. No production installer was produced. `ISCC.exe` was unavailable, and the release asset manifest remains unapproved with no bundled default avatar. SDK/Qt/codec notices, licensing, and clean-machine acceptance are still incomplete.

## OpenAmika comparison on 2026-11-14

The 2026-11-14 OpenAmika source comparison is documentation-only. Its Python
services use a browser avatar built from PixiJS 6.5.8, pixi-live2d-display 0.4.0,
and Cubism Core for Web. The `cubism4.min.js` file is the Pixi adapter bundle,
not a native Python binding. Its shared motion manager alternates idle and emotion
loops, which does not establish the original reference's independently composed
idle/action tracks. Its intended speech/emotion coupling, playback-chain fencing,
and motion-data preprocessing remain useful behavioral references. Actual source
calls the emotion/start callback before asynchronous decoding and `src.start(0)`;
this does not establish native device-acknowledged playback timing. No browser
renderer, dependency change, SDK download, application launch, or additional
native acceptance occurred.

Detailed source/API evidence is in
[the renderer comparison](docs/openamika-renderer-reference.md) and
[SDK provenance](docs/cubism-js-provenance.md). The browser bundle exports relevant
Framework classes and contains opacity/visibility/part/Core/render-state methods;
these do not supply a native Python ABI. Static hashes distinguish OpenAmika's
Core for Web from the original reference's Core. Exact Core versions were not
executed, and MIT application/wrapper licensing does not relicense Core.
The original 298-file inventory still verifies unchanged in
`.local/native-audit/openamika-review-reference.json`. Git remains on
`codex/python-migration` with 144 untracked files and no commits/tracked/staged
files. This audit added two Markdown documents and updated status only; tests and
native acceptance remain at the prior 1,081-passed/2-skipped checkpoint.

## Official Native Core bridge on 2026-11-14

Added four Python modules: `src/amika/avatar/native_core.py` owns aligned
MOC/model buffers, parameters/parts, explicit evaluation and immutable drawable
snapshots; `native_core_admission.py` retains reviewed DLL/ancestry pins and
validates x64 PE exports, dependencies and hashes; `native_motion.py` implements
bounded parameter curves and independent idle/action tracks; `native_core_probe.py`
supervises a separate headless child with bounded JSON, cancellation/deadlines,
confirmed exit and retained cleanup ownership. Added their four regression files,
`scripts/probe_native_core.py`, and `docs/native-core-sdk.md`.

The initial public r15 PDF review found four inconsistencies and kept DLL loading
blocked. The user then explicitly accepted both official software agreements
and authorized **“I accept; download the SDK”**. Official Native SDK 5-r.5 was
downloaded into ignored `.local/native-core-sdk/5-r.5/`; only its Core header,
Windows x64 DLL and original Core notices/docs were extracted. No sample assets
were extracted or SDK files placed in the distributable manifest.

The initial 34 used C signatures matched the actual acquired header, resolving
the PDF conflicts; the rendering extension below verifies **39 bindings**.
The bridge pins header SHA256
`6f1802780d1eb36ff39705e0764f9eeed9b41c313a13ac155270c6f4ad51d53f`, profile
`cubism-native-sdk-5-r.5-core-6.0.1`, and packed Core version `0x06000001`.
The DLL hash is `d883c00d114fdf6cef61f439feb23e02d000fdf683e092803010470b80dfaf09`;
static admission confirms x64, direct required exports and only `KERNEL32.dll`
imports. Actual isolated model runs confirm Core **6.0.1**, distinct from SDK
label 5-r.5. SDK provenance, exact hashes, terms and separate unresolved release
licensing are in `docs/native-core-sdk.md` and `THIRD_PARTY_NOTICES.md`.

Motion support remains parameter-only: linear/Bezier/stepped/inverse-stepped
curves, bounded fades, replacements and owner-token cancellation. Model and
PartOpacity targets, user events and absent parameter IDs reject admission.
At this headless checkpoint, full Framework looping, expressions, physics and
visual rendering remained unimplemented in this new path. The standalone GL
renderer and rebuilt executable are verified separately below; setup's existing
renderer remains the default.

| Command / check | Observed result and scope |
| --- | --- |
| `.venv/Scripts/python.exe -m pytest -q --basetemp=.local/pytest-native-core-pose-final` | **1,400 passed, 2 skipped**, 55.51 s, after final header/pose changes. Adds 319 checks: Core 97, DLL admission 54, probe/CLI 60, motion 108. Fake Core/curves, real Windows locks and tiny process fixtures establish those scopes only; actual Core checks are separate below. No microphone/live provider in automated checks. Earlier pre-acquisition suite: 1,394 passed/2 skipped, 54.74 s. |
| `.venv/Scripts/python.exe -m ruff check src tests scripts` | Passed after all implementation/review changes. |
| `scripts/probe_native_core.py --prepare-only --model <Witch/IceGirl> --report <new .local JSON>` | Both exit 0; metadata preparation only, 5/30 asset references and 0/3 motion groups. Core loading/native rendering/full parity false; no model copy, SDK, playback or recording. `.local/native-audit/native-core-prepared-witch.json`, `native-core-prepared-icegirl.json`. |
| Source `scripts/probe_native_core.py --model <Witch/IceGirl> --dll <official selected x64 DLL> --sha256 <reviewed hash> --data-dir <isolated .local> --report <new .local JSON>` | Both exit 0 on actual Core 6.0.1. Witch: MOC 5, 279 parameters/220 parts/617 drawables; IceGirl: MOC 4, 246/137/363; both 0 offscreens. Each checks actual parameter/part readback, independent synthetic idle/action composition/cancellation, 3 explicit evaluations and 3 distinct vertex hashes, disposed model, stopped child and cleaned snapshot. `.local/native-audit/native-core-pose-witch.json`, `native-core-pose-icegirl.json`. Initial IceGirl range-based readback report had unchanged geometry and is superseded by this stronger pose check. No GL/visual/new-renderer/frozen/full-parity acceptance. |
| `scripts/migration_inventory.py --reference '../my waipu' --verify` and read-only Git audit | Original 298-file inventory unchanged. Branch `codex/python-migration`, 0 commits/tracked/staged/remotes and 154 untracked files. This checkpoint adds 10 files and updates status; none staged. |

## Official Core Qt/OpenGL rendering on 2026-11-14

Added `src/amika/avatar/native_gl.py`, `native_gl_probe.py`, `native_shaders.py`,
their regression files, `scripts/probe_native_gl.py`, and `docs/native-opengl.md`.
The Python renderer consumes immutable copied Core geometry, UVs, indices,
render order, visibility/opacity, masks and multiply/screen colors. Five added
exact-header getters expose blend/color/parent metadata, for 39 total bindings.
Parent hierarchies and copied values are validated. GL draw does not evaluate
Core; the owning probe evaluates once before each snapshot.

Seven unchanged official GLSL 1.20 shader sources and original Framework legal
notices were extracted from the already accepted SDK archive into ignored
`.local`. Hash admission and retained file/ancestry pins cover their lifetime.
The Qt probe requests OpenGL 3.3 compatibility, uploads straight RGBA textures,
supports normal/additive/multiply drawing and normal/inverted clipping, and
restores caller framebuffer, viewport and touched GL state. Unsupported
offscreens/enhanced blends fail explicitly. IceGirl contains valid repeated
mask IDs: the corrected Core and GL admission preserve raw order/multiplicity
within aggregate limits. Earlier failed IceGirl diagnostics remain retained.

The console-only diagnostic uses the existing owned file/process/snapshot
boundary, bounded JSON IPC, deadlines/cancellation and confirmed worker exit.
DLL, model and shader files remain pinned through native disposal. The CLI
adds explicit `--native-core-render-probe` artifact options; it does not switch
setup or the default avatar session to the new renderer. SDK resources and
private models remain external to the frozen bundle.

| Command / check | Observed result and scope |
| --- | --- |
| Focused Core/admission/GL/probe/motion/shader suite, `--basetemp=.local/pytest-native-gl-stable` | **555 passed**, 7.26 s; deterministic Core/GL/providers plus owned process and Windows-lock fixtures. No actual GL/model or physical AEC acceptance from these tests. |
| Full `pytest -q --basetemp=.local/pytest-native-gl-final` | **1,636 passed, 2 skipped**, 61.31 s. `.local/pytest-native-gl-final.log`. No live provider, speech playback, microphone capture or optional model download. |
| `ruff check src tests scripts` | All checks passed. Independent final review found no concrete probe lifecycle/DTO/dispatch defects. |
| Source `scripts/probe_native_gl.py --model <Witch/IceGirl> --dll <selected DLL> --sha256 <reviewed hash> --shaders <selected directory> --data-dir <isolated .local> --report <new JSON> --screenshot <new PNG>` | Both exit 0 on actual Core 6.0.1: **7 frames**, generations **3/5/7**, three distinct image/vertex hashes, **420×620 / DPR 1.0**. Witch: 279 parameters, 617 drawables, 413 foreground draws/18 mask passes, alpha zero/partial/opaque **165306/1827/93267**. IceGirl: 246/363, 264/9, alpha **207910/1555/50935**. Both 0 offscreens; framebuffer restored, GL/model closed, workers stopped, snapshots cleaned. Final PNGs visually inspected. `.local/native-audit/native-gl-source-witch-stable.json`, `native-gl-source-icegirl-stable.json`. |
| Rebuilt frozen `--native-core-render-probe --avatar <Witch/IceGirl> --core-dll <selected DLL> --core-sha256 <reviewed hash> --shader-dir <selected directory> --data-dir <isolated .local> --report <new JSON> --screenshot <new PNG>` | Both exit 0 with Windows-only PATH and no PYTHONHOME/PYTHONPATH. Counts and all three captured image/vertex hashes match each source model; all native/worker/snapshot cleanup flags true. `.local/native-audit/native-gl-frozen-witch-stable.json`, `native-gl-frozen-icegirl-stable.json`. Full animation parity, physical capture and mixed-DPI flags remain false. |
| `scripts/build_prototype.ps1` and bundle audit | Build/audit pass; **347 files**, selected official Core DLL/header/receipt/Standard shader directory excluded. Existing third-party live2d-py resources remain bundled for the default renderer. `.local/build-native-gl.log`. Release unaccepted. |
| Rebuilt frozen default setup and Witch `--avatar`, isolated `.local` paths | Both exit 0 in the same Windows-only environment. Setup starts/cleans; default avatar renders **74 frames**, preserves 3 body axes, confirms window/SDK/pin release and stopped workers. `.local/native-audit/native-gl-frozen-setup-stable.json`, `native-gl-frozen-default-stable.json`. |
| Read-only Git/reference audit | Branch `codex/python-migration`, 0 commits/tracked/staged/remotes, **162 untracked files**. Reference baseline differs as described above; retained delta report identifies only added/changed filenames and does not rewrite the baseline. `.local/native-audit/native-gl-git-counts.json`, `native-gl-reference-delta.json`. |

Reproduction commands and shader contracts are in `docs/native-opengl.md`.
Seven frames and synthetic poses establish scoped source/frozen feasibility,
not full animation/controller equivalence, long-running lifecycle, actual
capture exclusion, mixed-DPI hardware, physical AEC or clean-machine release.

## Native animation components on 2026-11-14

Added `native_expression.py`, `native_physics.py`, `native_animation.py` and
`native_animation_probe.py`, with owning regression files. Extended
`native_motion.py`, Core/GL admission and the source/frozen renderer probe.
`--animate` is explicit and only accepted with the official-Core render check;
setup's ordinary avatar route still uses the existing renderer.

Motion now admits Model EyeBlink/LipSync/Opacity, reference PartOpacity parameter
routing, an explicit actual-part profile and V2 loop endpoint/fade behavior.
Metadata Loop remains separate from runtime selection. Expressions implement
bounded Add/Multiply/Overwrite, reference component ordering/clamping and owned
replacement/cancellation. Physics implements bounded rigs, fixed-step interpolation,
float32 caches and sequential inter-rig evaluation, preserving the inspected
reference's midpoint normalization, sequential rotation and zero X/Y output scale.
User events/callbacks, physics stabilization, virtual missing-ID state and full
Framework/controller/visual parity remain unaccepted.

Frame composition saves idle state before action/expressions/authored insertion
points/physics, then updates Core once and copies immutable drawables. Caller
data is admitted before advancement; native/component failure retires the
controller without publishing a partial frame. Qt repaint reuses the selected
timestamp's snapshot. Real animation JSON is read only from retained, pinned
snapshot files, with bounded reference/file/aggregate limits. The probe applies
the existing torso weight transform once to an owned in-memory copy after actual
Core catalogue discovery; source and snapshot bytes stay unchanged.

The default PartOpacity route deliberately matches the inspected reference's
parameter writes. Actual-part and foreground model-opacity rendering are explicit
supported channels, not claims of literal original visual parity. Witch's selected
model has no motion/expression assets, so its two pose tracks are reported as
synthetic; external banks are not discovered. IceGirl's three motions/twenty
expressions are admitted, but this diagnostic exercises only its first idle/action
and first expression. Original blink/breath/mouth/speech/idle/body/bank controllers
and playback-time coupling remain to port. See [native animation](docs/native-animation.md).

Two real failures were reproduced and fixed separately:

- Witch Core 6.0.1 physics returned drawable opacity **1.0000001192092896**.
  Copied snapshots normalize only one float32 ULP (`2**-23`) outside [0,1];
  larger/nonfinite values still reject, and native storage is untouched.
- The first full suite hit settings atomic-publication `StorageError`.
  Repetition reproduced **1/100** failures with Windows error **5** at
  `os.replace`; an actual reader denying delete sharing reproduced the same
  failure. The writer now retries only the same fully written/fsynced temporary
  file for Windows errors 5/32/33, at most 150 ms/nine attempts. Other errors fail
  immediately; permanent denial preserves the old target and cleanup behavior.
  Real held-reader and deterministic regressions pass, and the previously failing
  scenario subsequently passed **100/100** isolated repetitions. No settings or
  secret contents were logged, and no existing user state was inspected.

| Command / check | Observed result and scope |
| --- | --- |
| `pytest -q --basetemp=.local/pytest-animation-verified` | **1,885 passed, 2 skipped**, 71.68 s. `.local/pytest-animation-verified.log`. Earlier run: 1,870 passed/2 skipped/one storage failure, retained in `.local/pytest-animation-final.log`. Deterministic/Windows fixture results do not establish physical AEC, full controller parity or release acceptance. |
| `ruff check src tests scripts packaging/entrypoint.py` | All checks passed after implementation/review fixes. |
| Motion/expression/physics owning subsets | **139 / 72 / 84** passed. Admission, source ordering, fades, cancellation, loop boundaries, no accumulation, particle/interpolation history and budgets have deterministic evidence. |
| Animated source Witch | Exit 0: 61 controller evaluations, generations **1/31/61**, three distinct vertex/image hashes, 7 GL frames, 420x620/DPR1.0, 33 physics settings, 3 weighted body parameters, 180 changed physics outputs, two synthetic tracks/no expressions. Transparent/partial/opaque pixels, framebuffer/native/worker/snapshot close proof pass. `.local/native-audit/animation-source-witch-final.json`. Earlier failed opacity and unweighted diagnostics are retained separately. |
| Animated source IceGirl | Exit 0: 61 controller evaluations, generations **1/31/61**, three distinct vertex/image hashes, 7 GL frames, 420x620/DPR1.0, 3 admitted motions/20 expressions/37 physics settings, 0 ignored expression IDs/weighted body axes, 8 changed physics outputs. Its first idle/action and first expression are exercised. Transparency, framebuffer/native/worker/snapshot close proof pass. `.local/native-audit/animation-source-icegirl-final.json`. |
| Rebuilt frozen `--native-core-render-probe --animate`, Witch/IceGirl | Both exit 0 with Windows-only PATH and removed PYTHONHOME/PYTHONPATH. All three image/vertex hashes and component counts match each final source report; GL/model/worker/snapshot close proof pass. `.local/native-audit/animation-frozen-witch-final.json`, `animation-frozen-icegirl-final.json`. Full animation, physical capture, mixed-DPI and release acceptance remain false. |
| `scripts/build_prototype.ps1` / `scripts/check_bundle.py dist/Amika` | Final build and bundle audit pass; **347 files**, `.local/build-animation-final.log`. Selected Core DLL/header/receipt and private models are absent. The selected Standard directory remains external; the seven existing wheel FrameworkShaders are bundled for the ordinary renderer and match the selected shader bytes. `.local/native-audit/animation-bundle-review-final.json` distinguishes dependency resources from additional SDK copies. Release manifest unapproved; no production installer/clean-machine claim. |
| Frozen ordinary setup and default Witch avatar | Both exit 0 with the same Windows-only environment and isolated data. Setup starts/cleans; unchanged avatar route renders **75 frames**, retains 3 body axes and confirms window/SDK/pin/worker shutdown. `.local/native-audit/animation-frozen-setup-final.json`, `animation-frozen-default-final.json`. |
| Windows atomic-write regression/repetition | Real held-reader release and persistent-denial fixtures pass; persistent denial preserves the old file. Previously failing settings scenario **100/100 passed** after the fix; `.local/storage-test-repetitions-fixed/8af69990d8664311aaf4eec18bd40d65/summary.json`. Initial 1/100 reproduction and held-reader evidence retained in separate `.local/storage-*` directories. |
| Read-only Git/reference audit | Branch `codex/python-migration`, 0 tracked/staged/committed files or remotes, **173 untracked files**. Reference delta matches the preceding checkpoint exactly: 299 files, only the previously added bootstrap test/modified bootstrap source, unchanged HEAD. `.local/native-audit/animation-reference-delta.json`. Original baseline preserved; no reference application executed or reference files modified. |

No microphone recording, spoken playback, live provider contact or optional model
installation occurred. Physical audio remains preparation-only. Private models
and the selected Core DLL/header/receipt remain external. The new diagnostic
requires the explicitly selected Standard directory; its seven sources also exist
as unchanged bytes in the wheel's already bundled FrameworkShaders. No additional
SDK copy is collected. The earlier filename-only exclusion diagnostic classified
those dependency shaders too broadly and is retained separately; the final bundle
review records their actual provenance. Redistribution acceptance remains false.

## Authored animation controllers on 2026-11-14

Added twelve Python runtime modules and twelve owning/integration regression
files. `speech_motion.py` retains six gestures, thirteen emotion profiles,
20 ms rhythm analysis, same-speech tails and head/body gains 3.5/3.
`idle_motion.py` retains fifteen clips, 120 Hz integration and speech suppression;
`synthetic_tracking.py` retains the reference simplex/gaze convention and 0.3
speaking attenuation with injectable deterministic sources.
`authored_parameters.py`/`body_motion.py` retain catalogue fallbacks, physics
exclusion, span offsets, head follow, torso smoothing and body-lean helpers.
`face_motion.py` ports actual blink, breath and mouth smoothing.

`bank_motion.py`, `emotion_banks.py` and `expression_map.py` admit explicitly
supplied bounded immutable data and preserve selection, cues, face/blink
multiplication, speech blend, reactions, authored idle and comic timeline state.
Read-only selected Witch JSON admission found eighteen expressions, twenty
motions and seven symbol definitions. This is parsing/controller evidence, not
native bank/SVG rendering. No bank assets were copied into the product or loaded
automatically from existing user/reference state.

`authored_animation.py` composes these controllers at the original insertion
points in `native_animation.py`, preserving saved idle only and one Core update.
Review fixed local idle ownership while recorded/bank motion is present, speech
emotion routing through admitted expression names, and disabled-bank stale face
composition. `authored_motion_tracks.py` supplies explicit recorded idle/talking
requests with 0.45 idle fade-in, 0.3/0.4 talking fades and per-entry loop-fade
selection. Read-only activity queries include outgoing tails without composing
twice. A final review fixed a global loop-fade change that affected a foreign
motion. The reference defines talking start/stop without current automatic
callers; the optional native speaking adapter remains an explicit behavior choice.

`playback_motion.py` binds full playback identity, one actual clock object and
model session. It delays cues until a voice frame is consumed, excludes pauses
from speech position, fences cancellation/mute/model replacement and consumes
external final-drain acknowledgment. Successful same-speech tails persist when
`finish` precedes the next segment. Clock, controller and combined Core fixtures
pass; production playback/GUI wiring and physical speech remain unverified.

Added explicit atomic `PhysicsController.stabilize`; no original application call
was found, so diagnostics do not invoke it automatically. Authored Witch exposed
Core opacity up to `1.0000007152557373` (six float32 ULP above unity). A contained
61-frame raw scan retained that maximum. Copied snapshots now normalize only
within `8 * 2**-23`, with exact/next-float32/nonfinite rejection and unchanged
native storage fixtures. This is observed pinned-Core roundoff, not an SDK epsilon
guarantee. The initial rejected diagnostic and instrumentation remain in separate
`.local/native-audit/authored-opacity-*` evidence.

Updated `docs/native-animation.md`, nine `docs/parity.csv` rows, README and notices.
The simplex adaptation retains the complete Jonas Wagner MIT notice in source and
the bundled notice document. The selected Core/header/receipt and private avatars
remain external; SDK release review remains unaccepted. The source diagnostic
now evaluates one scripted speech cue plus real blink/breath/mouth and authored
offsets for 61 frames. It reports `authored_bank_loaded: false`,
`device_playback_coupled: false` and `full_animation_parity: false`.

| Verification | Result |
| --- | --- |
| `.venv/Scripts/python.exe -m pytest -q --basetemp=.local/pytest-authored-verified` | **2,433 passed, 2 skipped**, 69.90 s. `.local/pytest-authored-verified.log`. The preceding 2,426-pass checkpoint preceded the final per-entry ownership/admission checks. |
| `.venv/Scripts/python.exe -m ruff check src tests scripts` | Passed after the final runtime changes. |
| Final source/frozen Witch and IceGirl `--animate` | All exit 0; **complete reports are identical** between source and frozen for each model, including all image/vertex hashes, generations **1/31/61**, 61 authored evaluations and confirmed native/worker/snapshot cleanup. Witch: 33 physics settings, 3 weighted torso axes; IceGirl: 3 motions, 20 expressions, 37 settings, 0 weighted torso axes. Both use 2 blink/4 breath controls and the real mouth parameter. `.local/native-audit/authored-source-{witch,icegirl}-final.json`, `authored-frozen-{witch,icegirl}-bundled.json`, `authored-comparison-final.json`. |
| Final `scripts/build_prototype.ps1` and bundle-content audit | Passed; **347 files**, all **12** new authored runtime modules in the PYZ, selected official Core/header/receipt and private models excluded, seven selected Standard shader sources match the already bundled wheel bytes. The playback bridge required one explicit hidden import because production wiring is pending; the earlier 11-module content audit is retained. `.local/build-authored-bundled.log`, `.local/native-audit/authored-bundle-content-final.json`. Release acceptance remains false. |
| Final frozen setup and existing avatar route | Both exit 0 with Windows-only PATH and removed PYTHONHOME/PYTHONPATH. Setup starts and stops workers. The existing Witch renderer draws **93 frames**, preserves 3 prepared torso axes and confirms window/SDK/pin/worker close without cleanup errors. `.local/native-audit/authored-frozen-setup.json`, `authored-frozen-default.json`. Setup still uses the prior renderer; this does not establish production authored-controller integration. |
| Read-only Git/reference audit | `codex/python-migration`, zero commits/tracked/staged files/remotes, **197 untracked files**. Reference delta matches the previous checkpoint: 299 files, only the previously added bootstrap test/modified bootstrap source, unchanged HEAD. `.local/native-audit/authored-git-counts.json`, `authored-reference-delta.json`. |

Physical audio remains preparation-only. Production Core renderer replacement,
bank filesystem/snapshot loading, body/wing/half-body framing, SVG placement,
user events/callbacks, missing-ID virtual state, complete visual comparisons,
real device transitions and clean-Windows release acceptance remain open.

## Production avatar integration and Witch performance on 2026-11-14

The production integration and host performance checkpoint pass. Native Core
selection is available through normal setup/avatar startup, with owned preference
reads/saves, explicit bank admission, native framing/SVG comics, consumed-PCM
fixture relay, ordered commands, recovery and shutdown. Failed candidates preserve
the active renderer choice and model. Wing capability still requires an admitted
model expression; the parameter alone is insufficient. Physical audio remains
preparation-only, and full animation/product parity is not accepted.

The user requested Witch exclusively. Later actual model checks use Witch only.
Historical IceGirl evidence above remains historical; no further IceGirl model
was opened for this performance work.

The original single-window uninstrumented checkpoint drew 5.91 FPS. Repeated
geometry tuple creation, scalar validation, per-mesh GL work and collection
overhead caused the low rate. Final changes include:

- `native_core.py` / `native_animation.py`: guarded bulk writes, detached batched
  geometry/scalar copies, immutable byte layouts and opt-in buffered snapshots.
  Every frame still admits complete native spans/counts, finite data, references,
  scalar state, render order and generation. The eager tuple API remains intact;
  buffered properties accurately decode on demand after model disposal.
- `native_gl.py` / `native_gl_calls.py`: one packed upload, base-vertex draws,
  frame-local state caching, proven-native admission and scoped Windows draw/Qt
  uniform calls. Foreign or mutated snapshots remain strict. GL errors and caller
  state restoration remain checked. No shared error handler is disabled.
- `native_physics.py`, `face_motion.py`, `authored_catalogue.py`,
  `authored_parameters.py`, `body_motion.py`, `authored_animation.py`: remove
  redundant cloning/range construction while preserving arithmetic, rollback,
  ownership and strict foreign-frame admission. Exact baseline fixtures pass.
- `core_window.py` / `render_process.py`: coalesce unpresented frames, count unique
  generations with a stall-aware FPS denominator, copy bounded Qt alpha data
  without per-pixel wrappers, and tune finite collection frequency only inside
  the admitted Core child. Cleanup restores its configuration before forced exit.

Qt pointer wrappers passed mocked signatures but failed actual GL offset
admission; one owned tiny fixture exited with native fast-fail and unconfirmed
graceful cleanup. These failures remain in `qt-gl-binding-failure.json` and the
initial `witch-performance-qt-*.json` reports. They are not acceptance evidence.
The final scoped APIENTRY path passed twelve actual offscreen comparisons with
nonidentity matrix/color, zero/nonzero offsets and exact PyOpenGL pixel equality,
preserved pending errors, rejected a foreign context and closed all resources:
`native-gl-calls-comparison-actual.json`.

The external Witch metadata now declares eighteen expressions outside its model
directory. Generic admission correctly rejects those references. Tests explicitly
select `.local/witch-performance-selected/witch.model3.json`, an ignored private
five-asset copy retaining a source-metadata backup and omitting those external
declarations. Its bank is selected separately (47 files: 18 expressions, 20 motions,
7 passive SVGs). This is not support for the changed reference metadata. The
reference SHA256 remains
`11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`;
no reference file was modified by this task. No private assets enter the bundle.

| Verification | Final result |
| --- | --- |
| Full pytest and Ruff | **3,692 passed, 2 skipped**, 78.91 s; `python -m ruff check src tests scripts` passed. `.local/pytest-witch-production-final.log`. |
| Serial uninstrumented Witch, buffered versus eager | **37.33 unique FPS** in five seconds; whole-frame RGBA SHA256 identical at the same native generation, with no Core/authored evaluation added by capture. Native/pin/snapshot cleanup passed. `witch-performance-buffered-final-native.json`. |
| Thirty-second uninstrumented Witch | **37.30 unique FPS**, 1119 unique paints; frame interval p95 **28.77 ms**, maximum **39.46 ms**. Working set **238.4–259.0 MiB**, private bytes **1083.2–1103.3 MiB**, no sustained growth. One finite gen0 collection; native/snapshot cleanup passed. `witch-performance-buffered-sustained-final.json`. |
| Normal source and frozen Witch production fixture | Both valid: bank/framing, ten playback ACKs, comic cue, leading/voice/final-pause progress, drain/mute, stale sessions, owned replacement, controlled Qt context recovery and empty cache/worker cleanup. `witch-buffered-source-production-final.json`, `witch-buffered-frozen-final-probe.json`. Source readiness-only FPS samples were taken during bundling and are not steady performance acceptance. |
| Frozen normal route and saved restart | **33.36 FPS**, 271 unique frames over 8.094 s; saved restart **33.96 FPS**, 279 unique frames. Bank loaded, renderer native-core, no render/cleanup errors, all owners closed. `witch-buffered-frozen-final-performance.json`, `witch-buffered-frozen-final-save.json`, `witch-buffered-frozen-final-saved.json`. |
| Prototype build and content audit | Build/check passed; **348 files**, all **21 required modules** present, selected Core DLL/header/Standard directory and private models excluded. `.local/build-witch-performance-final.log`, `witch-buffered-bundle-final.json`. |
| Frozen doctor/setup | Both exit 0; setup worker cleanup passes. All frozen checks use Windows-only PATH, removed PYTHONHOME/PYTHONPATH and isolated repository data. `witch-buffered-frozen-final-doctor.json`, `witch-buffered-frozen-final-setup.json`. |
| Git/reference state | `codex/python-migration`, zero commits/tracked/staged files/remotes, **227 untracked files**; reference metadata hash unchanged from the detected external update. `witch-buffered-final-state.json`. |

Native reports above are under `.local/native-audit/`. This host uses NVIDIA
GeForce RTX 5050 Laptop GPU, OpenGL 4.6/NVIDIA 621.01. These checks establish a
Witch performance checkpoint on this host, not mixed-DPI, driver-reset, physical
suspend/resume, audio, clean-machine or release acceptance. Full feature parity
and supported-machine performance remain open. Overall scope estimate is about
30% (25–35% rough range), independent of test counts and FPS.

## Witch external expressions on 2026-11-14

Safe explicit import of the current Witch metadata is complete for Native Core.
`bank_import.py` admits only declared external expression files that exactly match
the selected bank's manifest. Generic model validation remains strict; external
MOC, texture, physics, motion and other asset references remain rejected.

- `model.py`, `snapshot.py`, `bank_import.py`: bounded pinned admission; a complete
  flat raw stage before Core; a second catalogue-dependent physics stage; exact
  source metadata backup, authenticated manifest/journal and native asset exclusion.
- `file_worker.py`, `loading.py`, `recovery.py`: exact response/provenance checks
  across both copies, predetermined cleanup leases, cancellation/deadline fencing,
  conservative backup recovery and unchanged legacy/no-bank behavior.
- `setup_window.py`, `__main__.py`: worker-owned explicit bank validation for setup,
  save and restart. Ordinary paired-save publication failure restores prior
  renderer preferences. Corrupt/locked/oversized progress rejects before saving;
  abrupt death between two-file writes remains a separate crash/release gate.
- `core_window.py`, `production_probe.py`, native asset readers: bounded current
  expression ownership/fade/paint evidence, complete catalogue cycling and backup
  exclusion. Existing expression/bank composition order remains intact.

The actual selected metadata declares eighteen face expressions and no expression
named `翅膀`. Wing capability therefore remains unavailable. Explicit Witch half
mode hides three admitted parts; full mode restores them. Neutral rest bounds
remain independent of speech/expression setup. Bank face composition can overwrite
shared expression parameters, so native command evidence does not establish full
visual/controller parity. No reference application, provider or audio device was
run. Physical audio remains preparation-only.

| Verification | Result |
| --- | --- |
| Full pytest checkpoint and final owning regressions | **3,808 passed, 4 skipped**, 103.67 s. Four tests added after that collection are covered by the final **34 passed** expression pipeline suite; current collection is 3,816 tests. Ruff passed after final runtime edits. `.local/pytest-witch-expression-final.log`, `.local/pytest-witch-expression-pipeline-final.log`. |
| Actual source import and buffered/eager pixels | **18 expressions, 23 native assets**; source backup SHA256 exactly matches `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. All native references are flat; backup is excluded. **37.67 unique FPS** over five seconds, frame interval p95 **28.97 ms**. Same-generation whole-frame RGBA hashes match, with no additional Core/authored evaluation. Native and snapshot cleanup passed. `witch-performance-expression-import-final.json`. |
| Normal source and frozen production route | Both valid, with the same eighteen-name catalogue and **54 expression checks each** across initial owner, replacement and controlled context recovery. Every check requires matching ACK, current controller ownership, complete fade-in and a later painted generation. Full/half native controls, fixture PCM relay, SVG cue, stale messages, geometry and confirmed cleanup pass; caches are empty. Screenshots inspected. `witch-expression-source-production.json`, `witch-expression-frozen-probe.json`. |
| Actual failed-import rollback | Unselected external expression and mutated private bank both reject before replacement. Active Witch remains alive and advances **12 -> 54 -> 77 frames**; active renderer selection and eighteen expressions remain intact. Source hash unchanged; cleanup/cache checks pass. Only the ignored private bank fixture was mutated. `witch-expression-rollback.json`. |
| Frozen normal route, save and saved renderer restart | All pass with eighteen expressions, selected bank and three prepared torso axes. Normal route **34.21 FPS**, 280 unique frames over 8.156 s; saved renderer restart **33.95 FPS**, 279 unique frames over 8.188 s. Restart explicitly selects the same model and reuses saved renderer/bank preferences. All native/worker owners close. `witch-expression-frozen-{performance,save,saved}.json`. |
| Frozen rejected renderer save | Exit 1 with `invalid_model`, `renderer_saved: false`; prior renderer preferences remain byte-identical. `witch-expression-frozen-rejected-save.json`, `witch-expression-frozen-rejected-save-audit.json`. |
| Build and bundle audit | Build/check pass; **348 files**, all **22 required modules**, final setup guard matches current source bytecode. Private models, selected Core/header and Standard SDK directory excluded. Frozen doctor/setup pass with Windows-only PATH and cleared Python environment. `.local/build-witch-expression-final.log`, `witch-expression-bundle-final.json`, `witch-expression-frozen-{doctor,setup}.json`. |
| Final state | `codex/python-migration`, zero tracked/staged files/remotes, **230 untracked files**. Selected source hash unchanged; source/frozen catalogues match and all checked owned caches are empty. `witch-expression-final-state.json`. |

Reports are under `.local/native-audit/` unless a full path is listed. All actual
model checks used Witch exclusively. Overall migration remains about **30%
(25–35% rough range)**; this narrow import milestone does not close feature parity,
physical device acceptance or clean-Windows release.

## Motion callbacks and virtual state on 2026-11-14

The animation callback/UserData and explicitly registered missing-ID state port
is implemented. Production enables both; real-only APIs retain their defaults.

- `native_motion.py`: immutable source-ordered UserData, began and natural/loop
  finish notifications; independent track ownership/fades; authenticated bounded
  dispatch, replay/revision/metadata/reentrancy fences. Composition never invokes
  callbacks. Cancellation does not invent natural completion.
- `native_virtual.py`, `native_core.py`: separate zero-initialized finite float32
  parameter/part state without fabricated physical bounds. Complete combined
  frame admission, rollback and revision checks preserve the real catalogue.
- `native_expression.py`, `core_assets.py`, `native_animation.py`: explicit selected
  missing-ID registration and motion/expression composition; virtual state stays
  outside Framework saved idle values. Authored capabilities, framing and physics
  still use real IDs. Missing physics normalization targets remain rejected.
- `core_window.py`: dispatch only after exact successful Core evaluation and GL
  paint. Pending notice frames block another evaluation; failure, replay, callback
  disposal/replacement and retirement fence publication. Native motion commands
  validate GUI-thread ownership, catalogue/index, weight and fade bounds.
- `animation_events.py`, `render_process.py`, `avatar_proxy.py`: proof-owned motion
  handles/ACKs and ordered session/frame/sequence event batches. Activation precedes
  events; terminal state retires queued commands. Full UTF-8 envelopes are bounded
  to 64 KiB. Virtual samples retain the full finite float32 range.
- `production_probe.py`: selected `Diagnostic` motions exercise painted events,
  cancellation, stale handles and virtual samples. Original Witch has no motions;
  its ordinary route does not opt into this fixture. Failure reports are bounded
  and captured before cleanup.
- `native_gl.py`, `core_window.py`, `render_process.py`: actual allocation failures
  report `memory_exhausted` with owned cleanup, instead of generic render/texture
  errors. This classifies the cause; it does not create additional system memory.

The ignored `.local/witch-motion-selected/witch.model3.json` is an explicitly
selected diagnostic derivative. Its five model assets and physics are raw copies
of Witch; the original metadata backup is byte-exact. Only controlled Diagnostic
curves/UserData and exact selected-bank expression paths were added. Production
PartOpacity remains parameter routing, so its two missing IDs are virtual
parameters. A separate direct Core check covers explicit virtual parts.

Native source runs with exception tracing passed three owners, 54 expression
checks, natural began/two-user/finished events, cancellation, stale handles,
replacement and controlled context recovery. These are instrumented native
synthetic-event checks: `witch-motion-source-trace.json` and
`witch-motion-source-trace-minimal.json`. Source uninstrumented overlapping
replacement attempts failed; pre-activation failures left the previous owner
healthy. Their reports remain separate. `witch-motion-source-guard-context.log` captured an actual NumPy
`MemoryError` allocating 1.05 MiB. The host had less than 1 GiB of commit headroom
during this investigation. The user chose to continue with current memory; no
unrelated application or engine was stopped and no OS memory setting changed.

A second explicitly selected ignored fixture,
`.local/witch-motion-memory-selected/witch.model3.json`, preserves the original
MOC, raw physics, display info and metadata backup. Its two textures are reduced
from 8192x8192 / 4096x8192 to 2048x2048 / 1024x2048. The source metadata and
controlled motion bytes match the first fixture; the bank remains an explicit
read-only selection. `witch-motion-memory-fixture.json` records exact copies and
texture hashes. This is a memory-constrained diagnostic, not full-resolution
visual acceptance or an automatic product quality change.

| Verification | Final result |
| --- | --- |
| Full regression suite / Ruff | **4,160 passed, 4 skipped**, 125.39 s. `python -m ruff check src tests scripts` passed. `.local/pytest-witch-motion-memory-final.log`. Earlier full checkpoints and the separately repeated diagnostic-marker failure remain in their original logs. |
| Actual Core virtual parameter/part fixture | Real catalogue remains **279 parameters / 220 parts**, 617 drawables. Initial virtual values are zero; Set/Add/Multiply retains parameter **-15**, explicit virtual part **2.5**, without physical clamps. Strict real-only setters reject virtual IDs. Native cleanup passed. `witch-native-virtual-state-final.json`. |
| Ordinary original Witch source render | **35.04 unique FPS** over 4.995 s; same-generation eager/buffered whole-frame RGBA hashes match with no extra evaluation. Eighteen expressions, exact selected source backup, flat references, native/snapshot cleanup. `witch-performance-motion-events-original.json`. This was an earlier full-resolution source check, separate from the reduced-texture fixture and final memory-error classification. |
| Full-resolution synthetic motion source with tracing | Two instrumented runs valid: **three owners / 54 expression checks**, painted natural events, cancelled future-event suppression, unchanged real catalogue, replacement, stale handles and controlled context recovery. `witch-motion-source-{trace,trace-minimal}.json`. Uninstrumented overlapping replacement remains memory-constrained; instrumented passes are not steady performance or full replacement acceptance. |
| Source/frozen reduced-texture motion / context recovery | **Both valid**, two owners and **36 expression checks each**; exact painted began/two-user/natural-finished batches, owned cancel ACKs, future-event silence, two rejected stale handles per run, virtual parameters **5.5 / 2.5**, real catalogue **279 / 220**, fixture PCM and full/half controls. All workers/snapshot/SDK owners closed, zero remaining snapshots. Screenshots inspected. `witch-motion-{source,frozen}-reduced-recovery-final.json`. Both intentionally avoid overlapping replacement; frozen uses Windows-only PATH with Python environment variables removed. |
| Final build / content audit | Build/check passed; **347 files**, all **26 required modules**, exact bundled final memory/dispatch/virtual-sample guards; private models, selected Core/header and Standard SDK directory excluded. `.local/build-witch-motion-memory-final.log`, `witch-motion-memory-bundle-final.json`. |
| Frozen doctor / native setup | Both exit 0 on the final bundle, with isolated repository data and Windows-only PATH. `witch-motion-memory-final-{doctor,setup}.json`. |
| Final reference / ownership / Git state | Selected Witch metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`; source/frozen workers stopped and owned snapshot count is zero. Branch `codex/python-migration`, zero tracked/staged files/remotes and **237 untracked files**. `witch-motion-final-state.json`. |

Reports are under `.local/native-audit/` unless another path is listed. Actual
model work used Witch exclusively. All event checks use controlled UserData;
original Witch metadata declares no motions. Source/frozen full-resolution
replacement, literal visual/controller parity, physical audio and clean-Windows
release acceptance remain open. Overall migration estimate remains about **30%
(25–35% rough range)**, independent of regression counts.

## Deterministic Witch frame composition on 2026-11-14

The expression/playback/body/SVG frame milestone is implemented. The new
diagnostic uses one seeded native production overlay and the actual admitted
playback-event mirror; it does not start the reference application or use an AI
provider, microphone or physical audio sink.

- `native_animation.py`, `core_window.py`: immutable frames retain the exact
  admitted speech time. Bank comic trigger/expiry uses the same consumed-PCM
  clock. Optional diagnostic seed and clock preserve ordinary runtime defaults.
- `native_comics.py`: current prepared SVG frames can be reprojected through the
  exact Core paint matrix at rounded framebuffer dimensions. Repainting retains
  admitted timing, alpha and scale without sampling options or advancing time.
  Alpha keeps its frame-delta fade; the head anchor can move while PCM stalls.
- `frame_scenarios.py`, `frame_probe.py`, `__main__.py`,
  `scripts/probe_avatar_frames.py`: eighteen checkpoints at fixed 60 Hz cover
  expression fade, leading pause, voice/stall/resume, final pause without drain,
  external drain, tails, mute and full/half controls with viewport resizing.
  Every intermediate tick must evaluate once and paint. Complete parameter/part
  and drawable hashes, exact projection/framing/SVG layout and whole-frame RGBA
  are recorded. Same-generation buffered/eager pixels and alpha classes match
  without another Core/authored evaluation. Failure reports preserve bounded
  memory causes and confirmed native/worker/snapshot cleanup. Publication uses
  exclusive new repository `.local` directories after native disposal.
- Owning regressions cover independent source composition/body projection,
  unsettled speech pose held by consumed PCM, blink/mouth bank semantics,
  fractional-DPI layout, prepared-frame ownership, bounded comparison/CLI,
  immutable captures and synchronous startup/cleanup failure paths. The frame
  runner suite has **85 passing tests** including actual immutable cue/gesture
  state and fully mocked orchestration; those mocks are not native evidence.

The explicitly selected ignored `.local/witch-frame-selected/witch.model3.json`
removes the prior synthetic Diagnostic motions. It retains original Witch MOC,
raw physics, display info and byte-exact original metadata backup, plus the
already reduced 2048x2048 / 1024x2048 textures and exact selected-bank expression
references. `witch-frame-fixture.json` records copied assets/texture hashes and
the derivative metadata SHA256
`3e74e5f358283d65c5ff7bde3e4f8541d52e866c4fdd34b458dfba8e80a91141`.
This is an explicit memory-constrained fixture, not full-resolution acceptance
or a product texture-quality change.

| Verification | Result |
| --- | --- |
| Final serial full regression / Ruff | **4,493 passed, 4 skipped**, 119.36 s. Final collection includes the additional immutable-pose and synchronous startup/cleanup tests. Ruff passed on final runtime/test/script sources. `.local/pytest-witch-frames-serial-final.log`. This serial rerun passed after the earlier host-memory failure; it does not close full-resolution native replacement. |
| Focused composition/comics/clock/window/scenario/CLI checks | **359 passed**, 1.82 s; owning runner **85 passed**, 0.57 s. Ruff passed. No provider/device or reference app was used. |
| Source/frozen native frames at DPR 1 | Both valid; **18/18 complete frame records identical**, including complete hashes, RGBA, SVG and projection. Stalled active PCM holds the exact speech pose and comic expiry while Core/drawables advance. Pending voice stays unvoiced; final pause cannot acknowledge undrained playback; external drain and mute fence ownership. Full/half part state differs. All owners and snapshots close. `witch-frame-source-v2/report.json`, `witch-frame-frozen-final/report.json`, `witch-frames-comparison-final.json`. |
| Source/frozen fractional Qt scaling | Both valid with `QT_SCALE_FACTOR=1.25`; **18/18 complete frame records identical**. Initial/full physical size 525x775; half logical 521x713 becomes 651x891. `witch-frame-{source,frozen}-dpr-125/report.json`, `witch-frames-comparison-dpr-125.json`. This is current-monitor Qt scaling, not mixed-DPI/multi-monitor hardware acceptance. |
| Native screenshot inspection | Source DPR-1 stalled/full and half frames inspected; transparent background, complete Witch and visible happy SVG confirmed. Inspection does not establish literal browser visual parity. |
| Initial source diagnostic and regression failures | First source attempt reached leading pause then rejected hashing immutable cue controller handles; corrected by hashing the full sampled pose/state while excluding its private cue handle. Its failed report remains separate and cleanup passed: `witch-frame-source/report.json`. First full collection: **4,475 passed, 4 skipped, 1 failed** in 141.81 s; the failure was actual `MemoryError` while copying a fixture texture in `test_avatar_expression_pipeline.py`. Windows also rejected some PowerShell starts with memory/paging exhaustion. The affected pipeline plus final runner rerun passed **119 tests**, 31.96 s. Logs: `.local/pytest-witch-frames-final.log`, `.local/pytest-witch-frames-memory-recheck.log`. |
| Build and exact bundled code | Build/check passed; **348 files, 28 required modules**, exact final frame/comic/runtime bytecode guards. Private models, selected Core/header and Standard SDK directory excluded. `.local/build-witch-frames-final.log`, `witch-frames-bundle-final.json`. |
| Frozen doctor/setup, reference and final ownership | Both frozen checks exit 0 with Windows-only PATH and cleared Python environment. Source reference SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. All five diagnostic caches contain zero snapshots. Branch `codex/python-migration`, zero tracked/staged files/remotes, **246 untracked files**. `witch-frames-frozen-{doctor,setup}.json`, `witch-frames-final-state.json`. |

Reports are under `.local/native-audit/` unless another path is listed.
[Diagnostic contracts and reproduction](docs/native-frames.md) distinguish
native shared consumed-PCM time from the reference global AudioContext clock.
Literal neutral-command semantics also remain distinct: reference neutral/netral/
null clears, while selecting the exact declared native `neutral` asset starts it.
Source/frozen determinism does not close those full controller/visual gates.
Original full-resolution uninstrumented overlapping replacement remains
memory-constrained, and physical audio, mixed-DPI hardware and clean-Windows
release remain unaccepted. Overall migration stays about **30% (25-35% rough
range)**; this estimate is independent of test or diagnostic frame counts.

## Native neutral-expression commands on 2026-11-14

The next literal controller gap is implemented: manual `neutral`, `netral` and
null clear current and outgoing expression entries immediately, matching the
read-only reference `live2dCompanion.js:459-465`. The imported eighteen-name
Witch catalogue, including its declared `neutral` asset, is retained as data.
That asset is no longer started by a manual neutral command. Previous milestone
reports above retain their historical semantics and evidence.

- `expression_map.py`, `native_expression.py`: bounded exact-name admission and
  read-only clear evidence that includes outgoing fades. Invalid names, NUL,
  malformed UTF-8 and missing wire fields reject before controller mutation.
- `core_window.py`: neutral calls the immediate controller stop without another
  Core evaluation. The later frame reports `cleared` only when no current or
  outgoing expression survives, and painting supplies the separate `presented`
  proof. Clearing preserves playback, banks, motion tracks and framing ownership.
- `avatar_proxy.py`, `render_process.py`: aliases use the canonical native
  `neutral` ACK name. A clear works without a declared neutral asset, but cannot
  enter an unready, stopped or retired renderer. Owned ACK and queue fencing
  remain intact; implicit missing fields cannot act as null commands.
- `production_probe.py`: catalogue cycling now distinguishes `start` from
  `clear`. A clear requires its ACK, a later authored/Core frame, actual clear
  state and painting. ACK alone, surviving current ownership or pending outgoing
  state cannot close the check. Deterministic regressions cover those failures.

Focused controller/proxy/production checks passed **315 tests**. The expanded
wire/controller suite initially had **240 passed, one failure** from a test
inserted inside an existing test; the placement was corrected and both affected
transport tests passed. This was a test-edit error, not a native renderer failure.
`.local/pytest-neutral-focused.log`, `.local/pytest-neutral-wire.log`. The actual
source production route passed **36 expression checks across two owners**,
including two acknowledged, later evaluated/painted neutral clears, full/half
controls, fixture PCM and controlled context recovery. Both owners and all
workers/snapshots closed: `witch-neutral-source.json`. Actual work uses the
already selected reduced-texture Witch fixture; full-resolution replacement,
physical audio and literal complete visual parity remain separate gates.

| Verification | Result |
| --- | --- |
| Final full regression / Ruff | **4,555 passed, 4 skipped**, 117.97 s. One final full run after focused checks and native source/frozen acceptance; Ruff passed on final runtime/test/script sources. `.local/pytest-witch-neutral-final.log`. |
| Real source and frozen production routes | Both valid; **36 expression checks each**, eighteen-name catalogues preserved across startup/context recovery. Each run includes **two owned ACKs followed by evaluated/painted `cleared: true` / `controller_owned: false` reports**. Full/half controls, consumed-PCM fixtures and recovery pass; all four native owners close and both caches have zero snapshots. `witch-neutral-{source,frozen}.json`. |
| Final build and code audit | One build/check passed; **348 files, 29 required modules**, exact bundled neutral admission, proxy, wire, controller, frame and diagnostic code. Private models, selected Core/header and Standard SDK directory remain excluded. `.local/build-witch-neutral-final.log`, `witch-neutral-bundle-final.json`. |
| Frozen doctor, explicit reference and final ownership | Frozen doctor exits 0 with Windows-only PATH and cleared Python environment. Witch reference metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`; zero diagnostic snapshots. Branch `codex/python-migration`, zero tracked/staged files/remotes, 246 untracked files. `witch-neutral-frozen-doctor.json`, `witch-neutral-final-state.json`. |

Reports are under `.local/native-audit/` unless another path is listed. Reproduce
the focused deterministic boundary checks with:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_avatar_expression_map.py tests/test_avatar_native_expression.py tests/test_avatar_core_window.py tests/test_avatar_proxy.py tests/test_avatar_production_probe.py tests/test_avatar_render_process.py -q --basetemp=.local/pytest-neutral-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
```

Overall migration remains about **30% (25-35% rough range)**. This closes the
manual neutral-command distinction recorded in the previous frame milestone.
The native shared consumed-PCM clock continues to follow the accepted playback
contract; it is not replaced by the reference global AudioContext clock.

## Native frame timing and Witch render requirements on 2026-11-14

`core_window.py` now caps animation delta at **50 ms**, matching the read-only
reference `live2dCompanion.js:1365`. First-tick zero delta, unchanged-timestamp
suppression, backward-clock rejection, one evaluation per admitted tick and
uncapped elapsed wall time are preserved. Normal ticks resume after a stall
without replaying missed animation time. Consumed-PCM snapshots still own speech
position, pause completion and drain acknowledgment.

- `test_avatar_core_window.py` adds boundary/long-stall/resumption regressions
  and an actual `PlaybackClock` fixture proving that uncapped wall sampling
  cannot advance held PCM or release speech before external drain.
- `test_avatar_comic_clock.py` keeps the 0.18 s comic fade and consumed-speech
  expiry checks, using enough 50 ms ticks to complete the fade.
- `test_avatar_core_motion_events.py` retains exact successful-paint dispatch,
  ordered batches and natural completion with the new capped animation time.
- `docs/native-frames.md` records the timing and actual Witch mode contracts.

The explicitly selected MOC SHA256
`388a7c69d1f5126012203951678f93c2e1df3a3cc878b8e5815996db4971fcdd`
matches original Witch byte-for-byte. Owned headless Core evaluation found **279
parameters, 220 parts and 617 drawables**: **558 normal / 10 additive / 49
multiply**, all with normal alpha blend; **60 masked drawables / 6 inverted /
19 mask groups / 95 mask references**. There are **zero offscreens** and no
unsupported packed modes. Default-frame multiply colors are unchanged; one
drawable has a nondefault screen color. The existing renderer already supports
these requirements. This audit closes the selected-Witch mode question; it does
not require speculative enhanced-blend/offscreen implementation. Other models
retain explicit rejection until their required rendering is implemented and
verified. The model and caller-owned MOC/model buffers closed after evaluation.
Headless admission alone is not rendered or full visual acceptance.

| Verification | Result |
| --- | --- |
| Final full regression / Ruff | **4,561 passed, 4 skipped**, 119.21 s, after the owning motion-fixture correction. Ruff passed on final runtime/test/script sources. `.local/pytest-witch-timing-serial-final.log`. The final suite was repeated only after the relevant fixture failure below. |
| Focused timing/playback/frame checks and motion correction | **314 passed**, 2.34 s; final owning clock/comic/motion recheck **104 passed**, 1.17 s. Ruff passed on final runtime/test/script sources. |
| Actual Witch render-mode audit | Headless native Core audit valid; selected/original MOC equal; zero unsupported modes/offscreens; model and native buffers closed. `witch-render-modes-timing.json`. |
| Serial source and frozen native frames | Both valid; **18/18 complete frame records identical**, including parameters, parts, drawables, projection, SVG and RGBA. Held PCM speech pose/comic expiry, pending voice, final-pause/drain, mute and body modes pass. All owners/workers close; both isolated caches contain zero snapshots. `witch-frame-{source,frozen}-timing/report.json`, `witch-timing-comparison-final.json`. Normal 60 Hz native records do not by themselves exercise a GUI stall; deterministic driver/PCM regressions cover that timing boundary. |
| One final build and exact-code audit | Build/check passed, 47.59 s; **348 files / 29 required modules**, including exact final `CoreFrameDriver.advance` and neutral/controller/proxy/wire guards. Private models and selected SDK remain excluded. `.local/build-witch-timing-final.log`, `witch-timing-bundle-final.json`. No runtime changes followed the build. |
| Frozen doctor, reference and final ownership | Frozen doctor exits 0 with Windows-only PATH and cleared Python environment. Reference metadata unchanged; branch `codex/python-migration`, zero tracked/staged files/remotes, **246 untracked files**. `witch-timing-frozen-doctor.json`, `witch-timing-final-state.json`. |
| Initial full-regression fixture failure | **4,559 passed, 4 skipped, 2 failed**, 118.11 s. Both failures were motion-event fixture expectations still assuming 100 ms per stalled tick; corrected to 50 ms event timestamps and enough ticks for natural completion, then all 104 owning checks passed. This was a test expectation change; the verified runtime build/native results remain current. `.local/pytest-witch-timing-final.log`. |

Reports are under `.local/native-audit/` unless another path is listed. Reproduce
the focused owning checks with:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_avatar_core_window.py tests/test_avatar_comic_clock.py tests/test_avatar_core_motion_events.py -q --basetemp=.local/pytest-timing-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
```

Reports use new isolated repository `.local` selections. Original Witch metadata
SHA256 remains
`11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`.
The frame diagnostic uses the existing explicit reduced-texture Witch fixture;
full-resolution replacement, literal browser visual parity, physical audio,
mixed-DPI hardware and clean-Windows release gates remain open. Overall migration
remains **about 30% (25-35% rough range)**. This is a completed renderer checkpoint,
not a measured full-feature percentage. The next priority is usable conversation.

## Native typed chat on 2026-11-14

The first usable typed-chat slice is implemented. Setup's final page now offers
**Open text chat** / **Buka chat teks**. Opening it starts only an owned worker;
it reads no chat credentials and makes no provider request. Explicit **Send**
loads saved settings and origin-bound DPAPI credentials on that worker, then
uses the saved `surface` adapter, including configured LLM inheritance. No
alternate provider or paid fallback is selected.

- `conversation/text_chat.py`: immutable validated native commands, completed
  alternating context pairs, bounded UTF-8 admission, a coalesced stream mailbox
  and one terminal event. Input/reply/context limits are **32 / 64 / 256 KiB**,
  with at most sixteen completed pairs. Cancellation crosses to the worker's
  async event, discards unpresented text and fences late output. Existing adapter
  cancellation/deadlines, partial-output retry restrictions and credentials
  remain intact. Provider/iterator cleanup precedes terminal delivery; uncertain
  cleanup retains its owner and prevents another request.
- `ui/chat_window.py`: actual native plain-text bubbles, Send/Stop/New chat,
  safe translated errors, explicit retry drafts, 20 ms bounded stream polling,
  turn/generation/sequence fencing and an in-memory transcript. Only completed
  text replies enter later requests. No text is persisted or imported, and text
  completion does not acknowledge played speech or become memory evidence.
- `ui/setup_window.py`: lazy chat opening/reuse and application-owned shutdown.
  Closed owners are removed only after confirmed worker cleanup; uncertain
  owners remain attached. `core/worker.py` stops its loop once during repeated
  nonblocking shutdown polls. The worker handler owns pure Python
  `TextChatService` state, never the Qt window; Qt remains on its owning thread.
- `conversation/probe.py`, `__main__.py`: explicit `--chat-probe` exercises real
  Qt widgets and the existing OpenAI-compatible adapter using owned HTTP
  fixtures. It requires new repository `.local` storage/report selections and
  rejects other routes before work starts. It reads no normal settings/secrets,
  opens no model/audio device and performs no external network request.
- Owning service/GUI/CLI/setup/worker regressions cover immutable snapshots,
  whole-context/reply budgets, fragmented UTF-8, raw-markup safety, incomplete
  streams, cancellation before/after admission, stale updates, visible private-
  error suppression, inherited provider routing, cleanup failure, retry drafts,
  fresh context and actual background-thread/Qt cleanup. `README.md` and
  `docs/native-chat.md` describe use and diagnostic reproduction.

| Verification | Result |
| --- | --- |
| Final full regression / Ruff | **4,618 passed, 4 skipped**, **116.77 s**. One final full run after the owning/lifetime checks and source/frozen chat probes; Ruff passed on final runtime/test/script sources. `.local/pytest-chat-final.log`. |
| Final focused checks / Ruff | **249 passed**, 5.35 s, including existing provider and frame-CLI regressions; Ruff passed on final runtime/test/script sources. `.local/pytest-chat-focused-final.log`. |
| Native source/frozen chat fixture | Both valid with the same **10 passing checks**: lazy opening, streamed bubble, completed context, owned cancel, surface inheritance, safe visible error, fresh chat, close cancellation, off-GUI provider I/O and all HTTP owners closed. All four fixture clients, three streams, worker and native window close. Frozen run uses Windows-only PATH with PYTHONHOME/PYTHONPATH removed. `.local/chat-probe-{source,frozen}/report.json`. This is actual Qt plus deterministic provider evidence, not real-provider, voice or full conversation acceptance. |
| One final build / exact bundled code | Build/check passed, **64.75 s / 348 files**. All **7 new chat/setup/worker/launcher module bodies** exactly match current source, including the fixture route; the existing **29 native required modules** and final renderer/neutral/timing guards also pass. Private models and selected SDK remain excluded. `.local/build-chat-final.log`, `.local/native-audit/chat-bundle-final.json`, `chat-native-bundle-final.json`. |
| Initial combined GUI failures and repair | First combined run aborted during Qt close; a second combined run reported a Windows access violation during GUI teardown. Standalone close and all 11 GUI tests passed before the lifetime repair. The worker callback previously captured the Qt window; it now captures only pure Python service state, and GUI fixtures explicitly request Qt-owned widget disposal. The repaired combined owning set passed **103 tests**, 2.63 s, followed by the final 249 focused checks and actual source/frozen probes. The initial failures are not acceptance evidence; notes are retained in `.local/native-audit/chat-initial-check-notes.md`. |
| Final doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH and cleared Python environment; source/frozen reports are identical and all owned checks pass. Original Witch metadata hash remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **254 untracked files**. `.local/native-audit/chat-frozen-doctor.json`, `chat-final-state.json`. |

This is basic native typed chat. Structured tone/sentence parsing, character
prompt assembly, surface/deep coordination, continuation deduplication,
reflection/proactive behavior and TTS remain unported. Their parity-inventory
rows remain pending. No synthetic speech acknowledgment, emotion controller or
memory evidence substitutes for those features. Existing Witch/native visual,
physical audio, mixed-DPI, licensed packaging and clean-Windows release gates
remain separate and open. Overall migration is now **about 35% (30-40% rough
range)**, an estimate based on the new usable text slice, not a test-count or
module-count completion score.

## Next concrete tasks after typed chat (superseded below)

1. Port the reference structured tone/sentence parser and character prompt
   assembly from `llmChat.js` / personality settings, with immutable sentence
   metadata and deterministic fragmented-stream regressions. Preserve exact
   reference semantics rather than deriving emotions from raw text.
2. Connect native surface/deep stages and continuation deduplication, then TTS
   scheduling through `PcmPlayer` and `AvatarPlaybackRelay`. Preserve turn,
   reply-part/speech/segment ownership, final-pause/external-drain acknowledgment,
   mute/interruption fencing and provider cancellation/deadlines. Reflection,
   proactive readiness and voice-input behavior remain distinct feature ports.
3. Continue remaining controller/visual acceptance and full-resolution
   uninstrumented source/frozen motion/overlapping replacement when sufficient
   Windows commit headroom is available. The selected Witch mode audit is closed;
   reduced-texture frame determinism does not close full visual parity.
4. Port vision, evidence-backed memory and PAP with deterministic fixtures and
   accepted capture-presence, deletion, cancellation and process ownership.
5. Keep physical audio preparation-only. Later user-authorized speech/AEC checks
   must cover intelligibility, interruption, mute, device switching and frozen
   capture; silent/fixture drain does not close this gate.
6. Verify mixed-DPI/multi-monitor hardware, capture backends, actual GPU reset,
   Windows suspend/resume and complete lifecycle supervision separately.
7. Finish approved SDK/default-avatar provenance, installer and clean-Windows
   install/setup/start/upgrade/uninstall after full feature parity. Release
   completion is not claimed.

## Structured native replies and character prompts on 2026-11-14

Native typed chat now uses the active full Amika character prompt, requests
structured JSON and decodes ordered legacy/segmented replies into readable
bubbles. The short surface prompt is ported as a constant for the next stage;
the current request still uses the saved surface provider slot with LLM
inheritance. No surface/deep orchestration is claimed. Both active prompt
constants and Fish catalogue order were compared directly with the explicit
read-only reference; the commented alternate persona and private character
card are excluded.

- `conversation/reply_parser.py` ports header scanning, canonical tone/register
  admission, immutable segment events, split JSON escapes and sentence
  boundaries. Nested, duplicate and late metadata cannot change admitted tone.
  Surrogate pairs are held until complete; malformed/unpaired escapes fail
  native admission. Bounds are 256 KiB raw response, 8,192-character header,
  128 segments and 64 nesting levels. A large single chunk with a short header
  is admitted independently of its text length.
- `conversation/reply_text.py` and `reply_stream.py` port streaming delimiter
  sanitization, ordinary parentheses/link labels, speech-only inline tags,
  Unicode spoken-text normalization and reference sentence merging. Sentence
  events retain tone/register/segment IDs, early-first delivery and configured
  pause values. Default sentence/segment pauses remain 200/150 ms; merging is
  disabled without TTS or with a positive sentence pause. Segment changes flush
  buffers and prevent tag/merger state from crossing tone boundaries.
- `conversation/prompts.py` assembles the full persona and independently gated
  speech-style/native-emotion instructions. History follows the newest-eight,
  700-token reference budget using UTF-16 code units and per-message rounding;
  the newest valid message is always retained, and current user input stays
  outside that history budget. Provider adapters/registry expose detached TTS
  options without a TTS request or credential exposure through that snapshot.
- `text_chat.py` extends the polled mailbox with immutable metadata, bounded
  to 2,048 events/256 KiB over the whole turn even when frequently drained.
  Cancellation drops pending text and metadata. `chat_window.py` retains
  metadata only on completed bubbles; failed/cancelled partial text stays out
  of future context. Final top-level reflection requests require valid completed
  JSON, strip C0/DEL and cap at 500 UTF-16 units. They never enter display/history
  and do not run reflection, acknowledge playback, create memory evidence or
  drive avatar motion.
- `conversation/probe.py` now exercises actual Qt and OpenAI-compatible code
  with fragmented structured HTTP fixtures. `README.md`, `docs/native-chat.md`
  and `docs/parity.csv` distinguish this partial conversation port from full
  source feature parity. The reference application was never run or modified.

| Verification | Result |
| --- | --- |
| Final full regression | **4,702 passed, 4 skipped**, 117.18 s. One full run after focused verification; `.local/pytest-reply-final.log`. |
| Focused owning regressions / Ruff | **164 passed**, 2.16 s; every split point in escaped segment JSON, malformed Unicode, header/raw bounds, nested tags, prompt/history budgets, sentence pauses, cancellation and real GUI ownership. Ruff passed on `src tests scripts`. `.local/pytest-reply-owning.log`. |
| Source and frozen chat probes | Both valid, **15/15 checks**, identical reports; early sentence, split Unicode/tag isolation, private reflection, persona/JSON mode, inherited context, cancellation/errors and all stream/client/window/worker cleanup. Frozen run used Windows-only PATH with Python environment cleared. `.local/reply-probe-{source,frozen}/report.json`. These use deterministic HTTP fixtures, not real AI providers or audio. |
| One final build / exact-code audits | PyInstaller completed at 48.58 s; bundle check passed, **348 files**. All **14 chat/parser/prompt/provider/setup/worker/launcher modules** match source code; active prompt constants and canonical Fish order match the reference. Existing **29 native modules and runtime guards** also match; private models and selected SDK/Core remain excluded. `.local/build-reply-final.log`, `.local/native-audit/reply-{bundle,native-bundle}-final.json`. No runtime changes followed the build. |
| Final doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH; all source/frozen checks and owners pass. Original Witch metadata hash remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **261 untracked files**. `.local/native-audit/reply-{frozen-doctor,final-state}.json`. |
| Initial focused request expectations | **52 passed, 3 failed**, 1.50 s: three existing tests still expected requests without a persona/JSON protocol. Updated those assertions and added structured real-adapter/GUI fixtures; the final owning/full runs pass. `.local/pytest-reply-focused.log` records the subsequent 118-check passing parser/chat run. |

Overall migration is now **about 37% (30-40% rough range)**. This is a small
increase from the usable typed-chat milestone, based on migrated behavior,
not test or file counts. Full conversation parity, physical audio, full Witch
visual acceptance, mixed-DPI/device lifecycle, licensed packaging and clean
Windows release acceptance remain open. No model/device diagnostic was repeated
for this text milestone, and no real provider or optional AI engine was used.

## Next concrete tasks after structured replies (superseded below)

1. Implement native surface/deep stages and continuation deduplication using
   the ported prompts/parser. Preserve reply-part and turn ownership, partial
   failure behavior, cancellation/deadlines and exact reference stage rules.
2. Connect admitted sentences to TTS scheduling through `PcmPlayer` and
   `AvatarPlaybackRelay`, retaining consumed-PCM timing, final pause/external
   drain acknowledgment, mute/interruption fencing and stale callback rejection.
   Reflection, proactive readiness and voice-input behavior remain separate ports.
3. Continue vision, evidence-backed memory and PAP with deterministic fixtures
   and the accepted capture-presence, deletion, cancellation and process rules.
4. Complete remaining Witch visual/controller and actual device/lifecycle gates
   when feasible; then approved SDK/default-avatar provenance, installer and
   clean Windows install/setup/start/upgrade/uninstall after full feature parity.

Reproduce the deterministic chat checks with fresh repository-local paths:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_reply_parser.py tests/test_reply_text.py tests/test_reply_prompts.py tests/test_text_chat.py tests/test_chat_gui.py tests/test_chat_probe_cli.py -q --basetemp=.local/pytest-reply-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --chat-probe --data-dir .local/reply-source-new --report .local/reply-source-new/report.json
.\dist\Amika\Amika.exe --chat-probe --data-dir .local/reply-frozen-new --report .local/reply-frozen-new/report.json
```


## Native surface/deep replies and continuation on 2026-11-14

Typed chat now follows the reference stage protocol: the optional surface uses
the short persona and at most one natural sentence/256 requested tokens; the
required main LLM supplies a deeper continuation when needed. Both use JSON.
An unavailable surface goes directly to the configured main slot. No alternate
provider or paid fallback is added. The intended product flow remains the
standard Windows installer, native setup, then Start Amika/chat with Witch;
installer and clean Windows acceptance remain separate release work.

- `conversation/coordinator.py` ports `say`, `say+think`, `think`, surface
  status handling, one-sentence limits even with zero-pause merging, silent
  completion, separate reply parts and partial failures. Both parts keep the
  same native turn/generation. Deep context contains the actual delivered
  reaction and bounded optional private guidance, with the original triggering
  user message unchanged. It never invents an intervening user response.
- `conversation/continuation.py` and `reply_stream.py` filter repeated opening
  sentences before display/speech sentence splitting and merging. Unicode NFKC,
  words, punctuation/case/whitespace and greeting-plus-`juga` rules match the
  reference. Quoted discussion, distinct continuations and later intentional
  repetition survive. Removed segments lose their tone/inline tags; kept
  speech/display alignment and private final metadata survive fragmented chunks.
  Uncertain prefixes release at 512 pending events or 4,096 UTF-16 units across
  display/speech rather than accumulating indefinitely.
- `text_chat.py` carries immutable part/stage/completion events through the
  bounded polled mailbox. Its metadata budget is now 2,048 events/512 KiB for
  the entire turn, allowing bounded part/sentence/completion text snapshots
  alongside the unchanged 64 KiB reply budget. Nested consumer/stage/provider
  generators explicitly close. A cleanup failure during normal iteration or
  mailbox delivery retains the underlying owner, prevents the next stage, and
  reports failed cleanup rather than fallback success.
- `chat_window.py` renders separate native reaction/continuation bubbles while
  storing one completed user/assistant history pair. Silent turns create no
  empty assistant context. A failed surface can preserve its actual visible
  reaction as deep context; deep failure after a delivered surface preserves
  that text with a stage warning. Deep failure without a surface fails the turn.
  Cancellation fences both stages and their pending text/metadata; completed
  text delivery never acknowledges playback or creates memory evidence.
- `conversation/probe.py` exercises two-stage HTTP fixtures through actual Qt
  and adapters. The source/frozen checks cover original-user context, inherited
  slots, stage request counts, early delivery, separate bubbles, duplicate
  removal, Unicode/tag/private-data isolation, cancellation and owner cleanup.
  `README.md`, `docs/native-chat.md` and the relevant `docs/parity.csv` rows
  describe the resulting behavior and the remaining memory/playback ports.

| Verification | Result |
| --- | --- |
| Final full regression | **4,743 passed, 4 skipped**, 124.65 s; `.local/pytest-stages-serial-final.log`. Final run includes the nested-owner cleanup correction. |
| Focused owning regressions / Ruff | **205 passed**, 2.93 s; fragmented repeated openings, stage mode/status, silent replies, overproduction, partial failures, cancellation, nested close failures, maximum reply admission, actual GUI parts/history and existing parser/prompt/setup/worker checks. Ruff passed on `src tests scripts`. `.local/pytest-stages-cleanup-final.log`. |
| Source and frozen native chat probes | Both valid, **19/19 checks**, identical reports; **8 stage requests / 6 owned HTTP streams / 4 clients**, all owners and GUI/worker closed. Frozen run uses Windows-only PATH and cleared Python environment. `.local/stages-probe-{source,frozen}-final/report.json`. Deterministic HTTP fixtures; no real AI provider or physical audio. |
| One final build and exact-code audits | Build/check passed; PyInstaller completed at 68.49 s; **348 files**. All **16 chat/stage/provider/setup/worker/launcher modules** match source code, including exact stage/persona prompts and Fish order. Existing **29 native modules/runtime guards** also match; private models and selected SDK/Core remain excluded. `.local/build-stages-final.log`, `.local/native-audit/stages-{bundle,native-bundle}-final.json`. No runtime changes followed the build. |
| Final doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH; all source/frozen checks and owners pass. Original Witch metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **265 untracked files**. `.local/native-audit/stages-{frozen-doctor,final-state}.json`. |
| Initial verification and correction | First owning run: **76 passed, 4 failed**, 1.53 s; a new deep fixture put tone/register after text, correctly ignored by admission. Corrected its field order; 202 then 204 owning checks passed. The first broad run was stopped at 83% to include a subsequently identified nested cleanup-owner fix; it is not acceptance evidence. Added the mailbox-delivery/failed-close regression, then 205 owning checks and the final full run passed. `.local/pytest-stages-initial.log`, `pytest-stages-final.log`. |

Overall migration is now **about 40% (35-45% rough range)**. This estimates
migrated behavior, not test/file counts. Staged native typed conversation and
continuation are implemented; TTS scheduling/playback integration, private
reflection jobs, proactive readiness, voice input, vision, evidence-backed
memory, PAP, complete Witch visual/device lifecycle and Windows release
acceptance remain distinct unfinished work. Reference memory recall and vision
context are not silently replaced by mocked or invented evidence. Witch assets
remain read-only and no model/device diagnostic was repeated for this milestone.

## Next concrete tasks

1. Connect the admitted stage/sentence events to TTS scheduling with the saved
   TTS slot, PcmPlayer and AvatarPlaybackRelay. Preserve speech/part/segment
   ownership, consumed-PCM timing, final pause/external drain acknowledgment,
   mute/interruption/cancellation and stale callback fencing. Use deterministic
   voice/device fixtures first; physical audio remains a separate authorized gate.
2. Port private reflection jobs, proactive quiet/readiness rules and voice input
   with their owning regressions and actual playback evidence requirements.
3. Continue vision, memory and PAP under the accepted capture-presence, freshness,
   deletion, safe-path, cancellation and owned-process rules.
4. Finish remaining Witch visual/device/lifecycle acceptance, approved SDK/avatar
   provenance, installer, and clean Windows install/setup/start/upgrade/uninstall
   after full feature parity.

Reproduce the deterministic staged-chat checks with fresh repository-local paths:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_continuation.py tests/test_coordinator.py tests/test_text_chat.py tests/test_chat_gui.py -q --basetemp=.local/pytest-stages-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --chat-probe --data-dir .local/stages-source-new --report .local/stages-source-new/report.json
.\dist\Amika\Amika.exe --chat-probe --data-dir .local/stages-frozen-new --report .local/stages-frozen-new/report.json
```

## Native staged TTS and playback on 2026-11-14

Native chat now offers an explicit **Voice** checkbox, default off. Voice-enabled
Send uses the saved TTS slot while native surface/deep text continues streaming.
The standard installer -> native setup -> Start Amika -> Witch/chat product
flow is unchanged; installer and clean-machine acceptance remain release work.

- `conversation/speech.py` preserves turn/generation, part/stage, speech/segment,
  global spoken sentence index and native/provider emotion. A bounded worker
  queue consumes admitted sentences independently of the LLM stream. Synthesis,
  decoding and playback remain sequential, with one PCM packet/device owner at a
  time. Playback duration does not spend the LLM's streaming deadlines. Text
  remains usable after ordinary TTS/decoder/device failure; turn completion waits
  for the scheduler and confirmed native cleanup.
- `audio/decode.py` uses pinned PyAV 16.1.0 off the GUI thread for actual MP3, WAV
  and Ogg/Opus decoding to 24 kHz mono PCM16 and measured speech rhythm. Encoded
  input is bounded to 8 MiB, voice to 29.2 seconds, leaving up to two 400 ms PCM
  pauses inside WASAPI's 30-second bound. Codec/container mismatches, extra
  streams, malformed data, excess duration and cancellation reject admission.
  Raw provider PCM remains unsupported without sample-rate/layout metadata.
- `ui/speech_playback.py` owns Qt playback control through `WasapiPcmPlayer` and
  the shared selected-avatar `AvatarPlaybackRelay`. Only the exact current,
  one-shot claimed worker packet can start playback. All consumers now reject
  malformed native counters, changed device frequency, reversed position/padding,
  wrong PCM shape, stale/forged success, incomplete pauses/drain and unconfirmed
  native worker cleanup before acknowledging speech. No Qt idle/wall clock or
  encoded/decoded completion substitutes for consumed PCM.
- `chat_window.py` connects audio packets and cancel events without transferring
  Qt owners to worker handlers. Mute latches for the current turn, cancels synthesis
  and owned playback, and keeps text running; re-enabling voice applies to the next
  turn. Stop/close fence late callbacks and keep turn/native owners until they
  settle. Setup injects the shared player/relay and joins owned audio only during
  post-GUI shutdown. An unconfirmed cleanup retains owners and halts new turns.
- Provider TTS cleanup uses a strict cooperative-unwind gate. Failed HTTP
  response/socket cleanup is retained through natural exhaustion, early close,
  cancellation and nested generators. A second successful close cannot erase the
  original failure. Decoder threads and receipt writes also retain their inputs
  until their bounded work exits.
- `speech_evidence.py` writes only the latest bounded `speech-playback.json`
  receipt in explicitly selected storage, retaining at most 128 device
  acknowledgments and the generation outcome. It contains no conversation, PCM,
  provider secrets or memory extraction. Existing receipts/user state are not
  imported. Reflection, proactive readiness and evidence-backed memory remain
  separate features.
- `voice_probe.py` and `--voice-probe` exercise actual Qt, saved-slot adapters,
  synthetic encoded WAV, decoding, consumed-PCM player and avatar relay with
  deterministic HTTP/WebSocket/native-worker fixtures. No real provider, physical
  audio, microphone, optional engine or private avatar is started. README, native
  chat/voice docs and the relevant parity rows describe the implemented behavior.

| Verification | Result |
| --- | --- |
| Final full regression | **4,878 passed, 4 skipped**, 129.17 s; `.local/pytest-voice-full-verified.log`. Includes 135 new owning voice/codec/cleanup/receipt/CLI regressions. |
| Focused owning regressions / Ruff | **294 passed**, 5.93 s; `.local/pytest-voice-owning-final2.log`. Setup-renderer follow-up **38 passed**, 1.48 s; `.local/pytest-voice-setup-fixed.log`. Ruff passed on `src tests scripts`. |
| Source/frozen voice fixture | Both valid and identical, **17/17 checks**; **6 stage requests / 4 actual Fish synthesis requests**, 3 clients, 6 HTTP streams, 4 sockets and 4 fake native workers, all closed. `.local/voice-probe-{source,frozen}-verified/report.json`. Frozen run used Windows-only PATH and cleared Python environment. These are fixture checks, not physical speech acceptance. |
| Source/frozen typed-chat fixture | Both valid and identical, **19/19 checks**; `.local/voice-chat-{source,frozen}-verified/report.json`. Existing lazy opening, native stages/context/deduplication, cancellation and HTTP/GUI cleanup remain verified with voice off. |
| Final build / exact-code and codec audits | Build/check passed, PyInstaller 70.88 s; **439 files**. All **26 conversation/provider/audio/setup/worker/launcher modules** match source, alongside the existing **29 native modules/runtime guards**. All **31 installed PyAV codec DLLs** and installed license/authors files match the bundle. `.local/build-voice-final.log`, `.local/native-audit/voice-{bundle,native-bundle}-final.json`. No runtime changes followed this build. |
| Final doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH. Witch metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **278 untracked files**. `.local/native-audit/voice-{frozen-doctor,final-state}.json`. |
| Initial corrections | First full run: **4,870 passed, 8 failed, 4 skipped**, 123.18 s; the eight setup assertions still referenced the replaced Qt sink. Updated them to verify no WASAPI worker/clock owner, then focused and final full runs passed. An integrated decoder fixture initially caused a native encoder access violation by changing track layout after the first mux opened all encoders; configuring every track before mux fixed it while retaining actual multi-stream rejection coverage. Corrected integrated run **105 passed**, 4.21 s. An ElevenLabs natural-exhaustion cleanup failure initially normalized incorrectly; strict response cleanup now retains that owner and its owning regressions pass. `.local/pytest-voice-full-final.log`, `pytest-voice-decoder-integration-fixed.log`, `pytest-voice-services-fixed.log`. |

Overall migration is now **about 45% (40-50% rough range)**, based on migrated
behavior rather than test/file counts. Native staged typed chat and TTS/playback
scheduling are implemented with deterministic source/frozen evidence. Physical
speech intelligibility, speaker/microphone echo rejection, device switching,
voice interruption and full Witch visual/device lifecycle remain unaccepted.

PyAV metadata/licenses are retained and its installed codec provenance is
recorded in `docs/native-voice.md` and `THIRD_PARTY_NOTICES.md`. The wheel reports
LGPLv3-or-later FFmpeg while including x264/x265 libraries without a complete
native notice/source bundle. Codec licensing/provenance, approved SDK/default
avatar packaging and clean Windows release acceptance remain unresolved. The
directory build is a development artifact, not a release approval. Reference
assets stayed read-only; no Witch rendering diagnostic was repeated here.

## Next concrete tasks after native voice

1. Port private reflection jobs and proactive quiet/readiness rules, preserving
   the 30-second quiet delay, two successfully played unanswered-turn limit,
   turn ownership, cancellation and actual playback evidence requirements.
2. Implement native voice input/PTT and VAD/interruption scheduling with owning
   deterministic device fixtures; actual microphone/AEC/device acceptance remains
   a separate hardware gate.
3. Continue vision, evidence-backed memory and Foto/PAP under the accepted
   capture-presence, freshness, deletion, safe-path and owned-process rules.
4. Complete remaining Witch visual/device/lifecycle acceptance, approved
   codecs/SDK/avatar provenance, installer and clean Windows
   install/setup/start/upgrade/uninstall after full feature parity.

Reproduce the deterministic voice checks with fresh repository-local paths:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_audio_decode.py tests/test_speech.py tests/test_speech_playback.py tests/test_voice_chat_gui.py tests/test_tts_cleanup.py tests/test_speech_evidence.py tests/test_voice_probe_cli.py -q --basetemp=.local/pytest-voice-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --voice-probe --data-dir .local/voice-source-new --report .local/voice-source-new/report.json
.\dist\Amika\Amika.exe --voice-probe --data-dir .local/voice-frozen-new --report .local/voice-frozen-new/report.json
```

## Native private reflection and automatic conversation on 2026-11-14

Native chat now provides an explicit **Automatic conversation** checkbox beside
**Voice**. Both default off in each new chat window. Selecting both permits
private reflection and automatic spoken follow-ups through the saved reflection,
LLM and TTS slots. Controls and private guidance currently remain in memory;
persistent advanced settings and legacy-default migration remain pending.

- `conversation/reflection.py` preserves the four reference prompts, bounded
  `SKIP`/`GUIDE`/`SPEAK` decisions, Unicode topic filtering, the newest 12 text
  history messages, a one-use private hint and replaceable/clearable plan.
  Decisions use JSON, the saved reflection slot and a 30-second deadline.
  Explicit iterator/registry cleanup retains failed owners.
- `conversation/proactive.py` supplies deterministic multi-chat policy with
  supplied monotonic time. Only the latest ready session can act, and busy work
  in any shared chat blocks automatic work. Idle eligibility requires 30 quiet
  seconds. Only successfully played automatic audio adds an unanswered turn;
  two such turns pause automatic work until user activity. Failed/no-audio
  attempts also wait for user activity. Requested reflection waits for its
  matching played reply, final pause, device drain and native cleanup.
- `conversation/automation.py` and `ui/conversation_automation.py` separate pure
  service workers from Qt supervision. Readiness discovery requires explicit
  Automatic + Voice opt-in and usable reflection/LLM/TTS slots; microphone
  permission is independent. Private hints/plans enter only deep system context.
  Automatic speech creates a fresh assistant-only turn, skips surface and never
  fabricates a user message or commits private guidance to history.
- Shared-chat typing cancels pending reflection and automatic generation/audio.
  `chat_window.py` fences stale automatic turns before accepting queued playback,
  visible text or history. Per-chat selection preserves another enabled chat.
  Closing retains the shared busy session until both workers and native playback
  settle. Independent service/mailbox cleanup ledgers keep failed owners reachable
  even when a concurrent future is cancelled or the window closes; failed cleanup
  halts new work. Strict OpenAI/Anthropic response/adapter cleanup preserves the
  original failed response owner during natural exhaustion and cancellation.
- `conversation/automation_probe.py` and `--automation-probe` exercise actual Qt,
  saved-slot adapters, deterministic HTTP/Fish/WAV decoding, consumed-PCM worker
  and avatar relay fixtures. The probe starts no physical audio, microphone,
  optional engine or private avatar, contacts no configured real provider and
  imports no existing user state. README, native chat/voice/reflection docs and
  11 relevant parity rows record the implemented behavior and remaining gates.

| Verification | Result |
| --- | --- |
| Complete regression, bounded processes | **5,030 passed, 4 skipped**, 153.24 s. All **118 test files** executed in **eight serial fresh processes**, with zero failures/errors and no omitted files. Includes 152 new reflection/policy/Qt/transport/CLI regressions. `.local/pytest-automation-batched/report.json`, per-batch JUnit XML/logs and `.local/pytest-automation-batched.log`. This is complete file coverage in batches; a single-process suite did not complete under current Windows memory pressure. |
| Focused owning checks / Ruff | **391 passed**, 12.54 s; `.local/pytest-automation-owning-final.log`. Covers new reflection/policy/Qt/transport/CLI and owning staged chat, voice, provider and setup regressions. Ruff passed on `src tests scripts`. Independent integration checks **198 passed**, 8.19 s; `.local/pytest-automation-integration-owning.log`. Read-only runtime review clear after ownership/cleanup corrections. |
| Source/frozen automatic-conversation fixture | Both valid and identical, **17/17 checks**; **4 reflection / 6 chat-stage / 6 speech requests**. All service, HTTP/socket, GUI and fake device owners closed. `.local/automation-automation-{source,frozen}-final/report.json`. Covers readiness, quiet delay, private GUIDE/deep context, hint consumption, assistant-only SPEAK, played-turn limits, cancellation and final drain. |
| Source/frozen voice and typed-chat fixtures | Voice **17/17**, typed chat **19/19**; each pair valid and identical, all owners closed. `.local/automation-{voice,chat}-{source,frozen}-final/report.json`. Frozen probes used Windows-only PATH, cleared PYTHONHOME/PYTHONPATH and one BLAS/OpenMP thread. These fixtures do not establish physical device or real-provider quality. |
| Final build / exact-code and codec audits | Build/check passed; PyInstaller completed at **55.08 s**, **439 files**. All **31 conversation/provider/audio/UI/worker/launcher modules** and **29 selected native modules** exactly match source code; existing native runtime guards also pass. All **31 PyAV codec DLLs** and installed license/authors files match. Private models and selected SDK/Core remain excluded. `.local/build-automation-verified.log`, `.local/native-audit/automation-{bundle,native-bundle}-final.json`. No runtime changes followed this build. |
| Final doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH. Witch metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **289 untracked files**. `.local/native-audit/automation-{frozen-doctor,final-state}.json`. |
| Memory-limited attempts and recovery | The first full-suite launch produced an empty log while the build ran. The initial build then failed importing `numpy.typing` after OpenBLAS allocation errors; `.local/build-automation-final.log`. A serial suite with one BLAS/OpenMP thread ended with pytest `MemoryError` after **2,109 passed, 34 failed, 3 skipped, 1 error**, 78.93 s; `.local/pytest-automation-full-verified.log`. These attempts are not acceptance evidence. The serial thread-limited build and fully enumerated eight-process suite above passed without application changes. No unrelated apps, system settings or reference files were changed. |

Overall migration is now **about 50% (45-55% rough range)**, estimated from
migrated behavior rather than test/file counts. Native staged typed chat,
TTS/playback, private reflection and automatic readiness now have deterministic
source/frozen evidence. Voice input/PTT/VAD, microphone interruption, vision,
evidence-backed memory, Foto/PAP, complete native setup and Windows release
acceptance remain unfinished. This GUI supplies no vision or recalled memory
to reflection. Persistent private guidance and advanced conversation settings
remain future setup/settings work.

Physical speech/AEC and device switching, complete Witch visual/device lifecycle,
codec/SDK/default-avatar provenance, managed optional-engine installation and
clean Windows install/setup/start/upgrade/uninstall remain separate gates. The
directory bundle remains a development artifact. Reference assets stayed
read-only; no Witch rendering/device diagnostic was repeated for this milestone.

## Next concrete tasks after native reflection

1. Connect native voice input/PTT to conversation with deterministic capture/STT
   fixtures, turn/deadline ownership, mute/cancel and stale-result fencing.
2. Port VAD and proactive voice interruption scheduling. Preserve separate
   capture/playback owners and echo-rejection requirements; microphone/AEC and
   unplug/replug acceptance remain actual-hardware gates.
3. Continue vision, evidence-backed memory and Foto/PAP with capture-presence,
   freshness, deletion, safe-path and owned-process rules; then persist complete
   native setup/settings and managed optional-engine flows.
4. Complete remaining Witch/device lifecycle and approved dependency/avatar
   provenance, installer and clean Windows release acceptance after full parity.

Reproduce the focused deterministic checks with fresh repository-local paths:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_reflection.py tests/test_reflection_transport.py tests/test_proactive.py tests/test_conversation_automation.py tests/test_automation_probe_cli.py -q --basetemp=.local/pytest-automation-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --automation-probe --data-dir .local/automation-source-new --report .local/automation-source-new/report.json
.\dist\Amika\Amika.exe --automation-probe --data-dir .local/automation-frozen-new --report .local/automation-frozen-new/report.json
```

The thread limits above scope verification processes to the current machine's
memory budget; they are not persisted application settings. Full batched-suite
membership, results and resource adaptation are recorded in the report above.

## Native PTT and speech-to-text input on 2026-11-14

Chat now offers a separate **Microphone** checkbox and **Hold to talk** button.
Microphone defaults off. Opening chat or selecting Microphone alone starts no
capture, provider discovery or transcription request. Press starts explicit
owned capture; release finishes sampling, and admitted speech enters the normal
surface/deep chat pipeline with optional voice output. Existing saved `stt`
configuration is required; managed hearing setup remains future work.

- `audio/capture_worker.py` adds explicit PTT mode and a graceful `finish()`
  distinct from cancellation. Qt sets only Python intent; the controller owns
  process/socket/native event operations. The default PTT child waits for start
  admission before constructing DMO. Release during blocked process startup,
  cancellation and deadline expiry prevent admission. Fixed-duration capture
  and existing custom fixture targets remain compatible. Successful PCM is
  published only after native capture closes, the child exits naturally and
  process/socket/event ownership is released; failed cleanup retains owners.
- `conversation/voice_input.py` admits 400 ms through 30 seconds of PCM16 mono
  at 16 kHz and creates WAV entirely in memory on its service worker. It uses
  only the saved STT slot, a 30-second provider deadline and strict cleanup.
  Transcripts are bounded to 32 KiB, with the reference JavaScript whitespace,
  minimum-three-UTF-16-unit, exact hallucination and mean-noSpeechProb > 0.5
  filters. Native STT responses have a 256 KiB JSON/128-segment admission bound.
  No recording is written to disk or imported from existing user state.
- `ui/voice_input.py` supervises capture and a lazy pure STT worker with one
  input ID/generation/activity token, reused for accepted ordinary chat. Typing,
  Send/Stop/New chat, microphone disable, close and newer shared-chat activity
  fence obsolete input while preserving drafts. PTT rejects an ordinary active
  reply or nonempty draft; it cancels proactive work and waits for provider and
  shared playback cleanup. Send during input cancellation waits for cleanup;
  the draft remains available for retry. Shared capture ownership blocks
  overlapping inputs and automatic work.
- Independent cleanup ledgers survive a cancelled concurrent future. Ledger
  recording precedes service inactivity; failed response/registry/native cleanup
  retains the actual owner and halts new work. Stale input retirement clears
  its own activity without overwriting another chat's newer sequence/session.
  Closed chat shutdown settles input before unregistering the shared session.
  A stopped capture without a valid result fails safely after confirmed cleanup.
- `conversation/input_probe.py` and `--input-probe` use actual Qt, multipart
  OpenAI-compatible STT and staged-chat adapters with synthetic capture/HTTP
  fixtures. Capture-controller/child ownership is exercised separately by source
  regression fixtures. The probe starts no physical microphone/audio, contacts
  no configured real provider and opens no private avatar or existing user state.
  README, native voice/reflection/input docs and eight relevant parity rows
  describe the implemented PTT portion and remaining continuous-hearing work.
- A full-suite memory failure exposed an existing Core admission read that
  reserved the maximum buffer for a 4 KiB DLL fixture. `native_core_admission.py`
  now reads the validated pinned file size plus one sentinel byte. Exact length,
  identity, hash, inspection and export checks remain intact. An 8 KiB allocator
  fixture proves valid admission and file-growth rejection without loading Core.

| Verification | Result |
| --- | --- |
| Complete regression, bounded processes | **5,182 passed, 4 skipped**, 151.78 s. All **123 test files** executed in **nine serial fresh processes**, zero failures/errors and no omitted files. Adds 150 input/STT/GUI/CLI/capture regressions and two bounded-read regressions. `.local/pytest-input-batched-verified/report.json`, per-batch JUnit XML/logs and `.local/pytest-input-batched-verified.log`. BLAS/OpenMP threads limited to one in verification processes; this is full coverage in batches. |
| Focused owning checks / Ruff / review | **438 passed**, 33.02 s; `.local/pytest-input-owning-final.log`. Capture/PTT/probe/DMO owning fixtures **91 passed**, 12.45 s; `.local/pytest-ptt-start-admission.log`. STT/strict-cleanup/provider checks **105 passed**, 1.40 s; `.local/pytest-native-stt-agent.log`. GUI has 37 owning scenarios, including newer-chat activity and single-shutdown unregister regressions. Ruff passed on `src tests scripts`; independent read-only review clear after fixes. |
| Bounded Core admission correction | **536 related checks passed**, 3.74 s; `.local/pytest-input-core-memory.log`. Independent **62 admission checks passed** with bounded-allocation/growth regressions; review clear. Static synthetic DLL fixtures only; no private model/Core/device diagnostic. |
| Source/frozen PTT fixture | Both valid and identical, **14/14 checks**; **6 synthetic capture sessions / 5 actual multipart STT requests / 2 chat-stage requests**, all HTTP, capture, service and GUI owners closed. `.local/input-input-{source,frozen}-final/report.json`. Covers explicit opt-in, release/cleanup admission, WAV/saved slot, ordinary history, short capture and stale typing/cancel/mute/close results. Frozen capture is a fixture, not physical microphone acceptance. |
| Source/frozen existing conversation fixtures | Automatic conversation **17/17**, voice **17/17**, typed chat **19/19**; each pair valid and identical, all owners closed. `.local/input-{automation,voice,chat}-{source,frozen}-final/report.json`. Frozen runs used Windows-only PATH, cleared Python environment and one BLAS/OpenMP thread. |
| Final build and exact-code/codec audits | Build/check passed; PyInstaller **81.21 s**, **439 files**. All **35 conversation/provider/audio/UI/worker/launcher modules**, **30 native modules** including the bounded admission correction, and existing native guards match source exactly. All **31 PyAV codec DLLs** and installed license/authors files match; private models and selected SDK/Core remain excluded. `.local/build-input-final.log`, `.local/native-audit/input-{bundle,native-bundle}-final.json`. Final audits stream binary hashing/comparison within the memory budget. No runtime changes followed this build. |
| Doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH. Witch metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **298 untracked files**. `.local/native-audit/input-{frozen-doctor,final-state}.json`. |
| Initial full-suite attempt | Stopped after batch four: **3,071 passed, 1 failed, 3 skipped**, 81.41 s; the 4 KiB Core fixture hit `MemoryError` at the maximum-sized read. `.local/pytest-input-batched/report.json` and batch-04.log. The bounded-read correction, owning allocator/growth checks and complete final run above passed. This initial attempt is not acceptance evidence. |

Overall migration is now **about 53% (50-55% rough range)**, estimated from
migrated behavior rather than test/file counts. Explicit native PTT/STT is wired
to staged chat with deterministic source/frozen evidence. Continuous listening,
VAD, automatic microphone interruption, actual microphone/AEC/device acceptance,
vision, evidence-backed memory, Foto/PAP, managed optional-engine setup and full
Windows release acceptance remain unfinished.

Physical microphone intelligibility and echo rejection, complete Witch visual/
device lifecycle, approved codec/SDK/default-avatar provenance and clean Windows
installer/setup/start/upgrade/uninstall remain separate gates. The directory
bundle remains a development artifact. Reference assets stayed read-only; no
Witch rendering, microphone or other physical-device diagnostic was repeated.

## Next concrete tasks after native PTT

1. Port native VAD/continuous-hearing state and automatic proactive voice
   interruption with deterministic capture/playback fixtures. Preserve mute
   revision, segment/turn ownership, echo-safe interruption, final drain and
   late-result cancellation. Actual microphone/AEC acceptance remains a hardware
   gate; explicit PTT remains available independently.
2. Continue vision, evidence-backed memory and Foto/PAP with capture presence,
   freshness, deletion, safe-path and owned-process requirements.
3. Persist complete native setup/settings, including hearing/advanced options,
   and managed optional-engine installation/recovery.
4. Finish remaining Witch/device lifecycle, dependency/avatar provenance,
   installer and clean Windows release acceptance after full feature parity.

Reproduce the input checks with fresh repository-local paths:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_ptt_capture.py tests/test_voice_input.py tests/test_stt_cleanup.py tests/test_voice_input_gui.py tests/test_input_probe_cli.py -q --basetemp=.local/pytest-input-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --input-probe --data-dir .local/input-source-new --report .local/input-source-new/report.json
.\dist\Amika\Amika.exe --input-probe --data-dir .local/input-frozen-new --report .local/input-frozen-new/report.json
```

## Native hands-free hearing and proactive interruption on 2026-11-14

Chat now offers a separate **Hands-free** checkbox, default off, requiring the
explicit **Microphone** opt-in. Idle listening permits automatic conversation.
Detected speech reserves the existing shared input identity and enters the
saved STT/staged-chat pipeline after capture and prior provider/playback owners
settle. PTT remains a separate explicit input control.

- `audio/dmo.py::iter_pcm` yields PCM16 mono at 16 kHz on its native owner
  thread. `audio/listening_worker.py` supervises an admitted child and bounded
  listening epochs of at most 30 seconds. Immutable frames carry exact session,
  generation, sequence, sample offset and observed timestamp. Each frame is at
  most 4,096 bytes; at most 64 frames wait for delivery. Invalid packets, gaps,
  stale delivery and overflow cannot silently reuse earlier samples. Clean
  completion requires natural child exit and process/channel/event cleanup.
  Cancellation during blocked startup prevents DMO admission. Qt sets intent
  and polls; native cleanup and joins stay on owned background threads.
- `audio/vad.py` implements start RMS > 0.055, continuation RMS > 0.035,
  silence > 900 ms and 400 ms through 30 seconds of actual captured PCM.
  Reversed timestamps or gaps > 100 ms discard partial speech. Observed time
  never creates fabricated PCM. A partial segment can finish at a clean native
  epoch boundary only after confirmed cleanup and the captured-sample minimum.
  Native signed-PCM RMS differs from the browser's 8-bit quantization; matching
  acoustic sensitivity remains a hardware check.
- `ui/hearing.py` owns listening selection, VAD and segment handoff. Automatic
  voice interruption requires a matching local live attempt, proactive turn,
  owned speech packet and playback identity, enabled/unmuted output and the
  configured DMO AEC flag. RMS must remain strictly above 1.5 times the start
  threshold for 200 ms, with no gap above 100 ms. Another chat's proactive
  playback does not authorize interruption. Cancelling playback does not
  acknowledge speech; STT waits for all affected provider/playback owners.
- Typing, Send, Stop, New chat, microphone/Hands-free disable, PTT, close and
  conflicting activity fence obsolete frames, segments and transcripts. A
  150 ms playback tail precedes normal idle detection. Failed cleanup retains
  actual owners and halts new work. Closing or muting the selected listener
  falls back to the newest enabled surviving chat after cleanup, preserving any
  newer selection. Setup retains retired chats until their listeners settle.
- `ui/voice_input.py` accepts confirmed in-memory PCM with the same segment
  identity/generation/activity token and uses the existing WAV/STT service.
  Both PTT and handed-off segments wait for other busy registered sessions.
  There is no recording file, implicit provider fallback or imported user state.
- `conversation/hearing_probe.py` and `--hearing-probe` exercise actual native
  Qt controls, multipart STT and staged-chat adapters with deterministic capture
  and HTTP fixtures. Owning GUI regressions separately cover sustained local
  proactive interruption and cross-chat cleanup fencing. README, native
  audio/input/hearing/voice/reflection docs and seven relevant parity rows record
  the implemented behavior and remaining gates.

| Verification | Result |
| --- | --- |
| Complete regression, bounded processes | **5,371 passed, 4 skipped**, 177.99 s. All **128 test files** executed in **nine serial fresh processes**, zero failures/errors and no omitted files. `.local/pytest-hearing-batched/report.json`, per-batch JUnit XML/logs and `.local/pytest-hearing-batched.log`. BLAS/OpenMP threads limited to one in verification processes. This is complete file coverage in batches, not a single-process suite result. |
| Focused owning checks / Ruff / review | **505 passed**, 64.20 s; `.local/pytest-hearing-owning-final.log`. Pure VAD/gate **68 passed**; `.local/pytest-native-vad-final.log`. Listening/DMO/capture/PTT **133 passed**, 19.19 s; `.local/pytest-listening-owned-final.log`. Hearing GUI **35 passed**, 2.10 s. Ruff passed on `src tests scripts`. Independent read-only review clear after correcting stale selection on listener retirement and cross-chat provider-cleanup fencing. |
| Source/frozen hands-free fixture | Both valid and identical, **17/17 checks**, **5 capture epochs / 1 multipart STT request / 2 chat-stage requests**; all capture, service, HTTP and GUI owners closed. `.local/hearing-hearing-{source,frozen}-final/report.json`. Covers explicit opt-ins, idle readiness, thresholds/hysteresis/silence, exact WAV/cleanup, restart/stale epochs, draft, mute and close. No physical microphone/audio or real provider was used. |
| Source/frozen existing conversation fixtures | PTT **14/14**, automatic conversation **17/17**, voice **17/17**, typed chat **19/19**; every pair valid and identical, all owners closed. `.local/hearing-{input,automation,voice,chat}-{source,frozen}-final/report.json`. Frozen runs used Windows-only PATH, cleared PYTHONHOME/PYTHONPATH and one BLAS/OpenMP thread. `.local/native-audit/hearing-frozen-probes.json`. |
| Final build and exact-code/codec audits | Build/check passed; PyInstaller **79.68 s**, **439 files**. All **40 conversation/provider/audio/UI/worker/launcher modules**, **30 native modules** and existing native guards match source exactly. All **31 PyAV codec DLLs** and installed license/authors files match. Private models and selected SDK/Core remain excluded. `.local/build-hearing-final.log`, `.local/native-audit/hearing-{bundle,native-bundle}-final.json`. Binary hashing/comparison streamed within the memory budget. No runtime changes followed this build. |
| Doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH. Witch metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **308 untracked files**. `.local/native-audit/hearing-{frozen-doctor,final-state}.json`. |

Overall migration is now **about 57% (55-60% rough range)**, estimated from
migrated behavior rather than test/file counts. Native hands-free VAD and
automatic voice interruption now have deterministic ownership/cancellation
evidence, with source/frozen hearing integration verified. The DMO
`echo_cancelled` flag records the configured AEC path; it does not measure echo
rejection or matching speaker-stream behavior. Physical microphone/AEC/device
acceptance remains pending.

Vision, evidence-backed memory, Foto/PAP, persisted advanced hearing settings,
complete native setup and managed optional-engine installation/recovery remain
unfinished. Complete Witch visual/device lifecycle, approved native dependency/
codec/default-avatar provenance and clean Windows install/setup/start/upgrade/
uninstall remain separate release gates. The directory bundle is a development
artifact. Reference assets stayed read-only; no private avatar or physical-device
diagnostic was repeated for this milestone.

## Next concrete tasks after native hands-free hearing

1. Implement native vision monitor/capture ownership: independent screen/webcam
   sessions, monitor-presence cancellation, latest-frame scheduling, source and
   generation fencing, scene signatures/freshness and temporary explicit fresh
   inspections. Closing the last monitor must stop continuous capture and clear
   visual context. Start with deterministic capture/provider fixtures.
2. Integrate vision routing/commentary, then evidence-backed memory and Foto/PAP
   with acknowledged-speech evidence, deletion fencing, image admission,
   safe-path and owned-process rules.
3. Persist complete native setup/settings, including hearing/advanced options,
   and managed optional-engine installation/recovery.
4. Finish microphone/AEC and remaining Witch/device acceptance, dependency/avatar
   provenance, installer and clean Windows release checks after feature parity.

Reproduce focused hearing checks with fresh repository-local paths:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_audio_dmo.py tests/test_listening_worker.py tests/test_vad.py tests/test_proactive_voice_gate.py tests/test_hearing_gui.py tests/test_hearing_probe_cli.py -q --basetemp=.local/pytest-hearing-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --hearing-probe --data-dir .local/hearing-source-new --report .local/hearing-source-new/report.json
.\dist\Amika\Amika.exe --hearing-probe --data-dir .local/hearing-frozen-new --report .local/hearing-frozen-new/report.json
```

## Native vision monitor and capture on 2026-11-14

Chat now opens a native **Vision monitor**. Screen and webcam continuous sources
default off. Opening the monitor starts no capture, camera discovery, credentials
lookup or provider request. Users select an explicit physical-pixel screen region
or discover/select a camera. Admitted images use the saved image-capable `vision`
slot and stream source-bound descriptions into the native monitor.

- `vision/contracts.py`, `vision_signature.py`, `continuous_vision_source.py` and
  `vision_monitor_presence.py` preserve independent source/session/generation,
  increasing sequence, bounded timestamp/image/signature admission and monitor
  presence. A source retains only the latest capture, one pending frame and one
  inflight owner. Screen uses 128-by-72 signatures and tile threshold 3; webcam
  uses 64-by-48 signatures, exposure/noise compensation and mean threshold 5.
  Unchanged captures reverify observations without another inference. Inference
  starts at least two seconds apart; current/recent context expires after five
  seconds. Retired/future/stale frames and late completions supply no current
  context. Retiring state clears images/pending/context but retains actual
  inflight ownership until cleanup completes.
- `vision/capture_worker.py` owns native screen GDI or Qt webcam capture on a
  background thread. GDI releases/retries stay on their acquiring thread. Webcam
  constructs `QCamera`, capture session, sink and event loop on its owner, selects
  an exact camera ID and admitted format, coalesces native frames and confirms
  QObject destruction before stopped. Native cleanup failure retains its actual
  owner/thread; cancellation alone is not release proof. `camera_inventory.py`
  performs explicit bounded camera discovery off the GUI thread and retains
  blocked discovery owners when the monitor/chat closes.
- `vision/image.py` admits JPEG headers/bytes and native dimensions before image
  allocation. Captures are at most 4,096 pixels per dimension/four million pixels;
  inference/preview JPEGs fit within 1,280 by 720, preserve aspect ratio and do not
  enlarge small inputs. Frame delivery retains one newest immutable image, with
  at most 8 MiB of JPEG bytes. Native resizing and reference luma rounding are
  deterministic; browser interpolation/device quality is not claimed equivalent.
- `vision/vision_capture.py` lazily streams only the saved vision slot, with a
  30-second deadline, 8 KiB text and 4,096 event bounds. Question context is bounded
  and cannot override the source prompt. Iterator/registry cleanup has an
  independent ledger recorded before service inactivity; cancelled futures do
  not hide failed owners. Images, descriptions and secrets enter no ordinary
  settings, exports, public status events or recording files.
- `vision/session.py` and `ui/vision_monitor.py` share capture ownership across
  chat monitors. Closing one monitor preserves a surviving monitor. Closing the
  last monitor immediately clears continuous context and cancels capture/provider
  work; reopening waits for old native/provider cleanup before new sessions.
  Source edits and late results fence prior epochs. Chat, setup and automation
  retain closing owners until vision/discovery settles. GUI slots poll; native
  joins occur only during final shutdown. Failed cleanup halts new vision work.
- **Inspect now** requests a new temporary capture. It waits for prior source
  owners, holds its first admitted image, then waits for intentional capture
  cancellation/clean success and native closure before description. A device,
  image or clock failure invalidates the held image. Expired/failed capture never
  substitutes cached context. Separate explicitly selected temporary inspections
  can operate without a monitor and supply request-bound results without enabling
  continuous context. Closing an originating monitor cancels its inspection;
  completed inspection text clears on retirement/reselection/new continuous epoch.
- `vision/probe.py` and `--vision-probe` exercise actual native Qt controls and
  the OpenAI-compatible image streaming adapter with synthetic capture/HTTP
  fixtures. README, `docs/native-vision.md` and **15 relevant parity rows** record
  the implemented portion. Conversation routing, chat-turn inspection ownership,
  reflection context and relevant spontaneous visual commentary remain unported.

| Verification | Result |
| --- | --- |
| Complete regression coverage, bounded processes | **5,683 passed, 4 skipped**. All **138 test files** accounted for by **ten successful serial fresh batches**, zero final failures/errors and no omitted/duplicate files. Nine passing unrelated batches were retained; the affected vision batch was rerun after the final source-selection cancellation fix and passed in **6.80 s**. `.local/pytest-vision-batched-current/report.json` identifies the two changed vision runtime modules, current owning batch, and every preserved evidence directory. The previous recovery took **8.33 s** after an initial **161.38 s** attempt that included its failed fixture. This is complete file coverage assembled from passing batches with targeted reruns, not a single-process or uninterrupted full-suite result. |
| Focused owning checks / Ruff / review | Pure state/signature/presence **111 passed**, 0.36 s; `.local/pytest-vision-state-final.log`. Native capture/image/Qt lifecycle **100 passed**, 0.76 s; `.local/pytest-vision-capture-final.log`. Saved-slot/transport/strict cleanup **46 passed**, 0.48 s; `.local/pytest-vision-provider-final.log`. Session/monitor/discovery/CLI plus changed chat/setup/automation **108 passed**, 6.50 s; `.local/pytest-vision-gui-final-verified.log`. Final source-selection session/monitor checks **30 passed**, 0.91 s; `.local/pytest-vision-selection-final-verified.log`. Ruff passed on `src tests scripts`; independent read-only review clear after all four corrections described below. |
| Source/frozen vision fixture | Both valid and identical, **17/17 checks**, **5 capture sessions / 3 vision requests**; all capture, metadata-discovery, provider/HTTP, service and GUI owners closed. `.local/vision-current-vision-{source,frozen}-final/report.json`. Covers lazy defaults, explicit region/device, independent sessions, native preview/description, unchanged revalidation/expiry, last-monitor closure, reopen cleanup, stale frames, temporary fresh/no-cache inspection, exact JPEG/saved slot and off-GUI provider I/O. No physical screen/camera/audio, configured real provider, private avatar or existing user state was used. |
| Source/frozen existing conversation fixtures | Hearing **17/17**, PTT **14/14**, automatic conversation **17/17**, voice **17/17**, typed chat **19/19**; every pair valid and identical, all owners closed. `.local/vision-current-{hearing,input,automation,voice,chat}-{source,frozen}-final/report.json`. Frozen runs used Windows-only PATH, cleared PYTHONHOME/PYTHONPATH and one BLAS/OpenMP thread. Frozen runner passed in **8.95 s**; `.local/vision-current-frozen-probes.log`. |
| Final build / exact-code and codec audits | Build/check passed; PyInstaller **67.09 s**, **439 files**. All **51 selected application modules**, **30 selected native modules** and existing native guards match source exactly. All **31 PyAV codec DLLs** and installed license/authors files match. Private models and selected SDK/Core remain excluded. `.local/build-vision-current.log`, `.local/native-audit/vision-current-{bundle,native-bundle}-final.json`. Binary hashes/comparisons stream within the memory budget. No runtime changes followed this build. |
| Doctor/reference/repository audit | Frozen doctor exits 0 with Windows-only PATH. Witch metadata SHA256 remains `11f7dc6a9b7861dc10787546067641720ae8462b20723eb5c11d7edf5a815171`. Branch `codex/python-migration`; zero tracked/staged files/remotes; **331 untracked files**. `.local/native-audit/vision-current-{frozen-doctor,final-state}.json`. |
| Review and fixture corrections | Review found that an explicit capture failure could publish a held image, camera metadata discovery ran in a GUI slot, and completed inspection text could mask a new source. Fixed with outcome admission, owned off-GUI discovery and result retirement. A final check also found that selection edits during temporary inspection could leave the old source running while Continuous was off; explicit retirement now fences those edits, with screen/camera GUI regressions. Final owning checks, source/frozen probes and read-only review passed. The initial source probe left injected fixture HTTP clients open; its fixture wrapper now closes them explicitly. `.local/vision-vision-source-final.log` records that failed attempt; the verified pair above passes. Full batch nine exposed a test dereferencing a discovery worker already released by GUI polling; its predicate now accepts confirmed early retirement. Initial suite: **5,577 passed, 1 failed, 4 skipped**, with batch ten not yet run; final coverage above passes. |

Overall migration is now **about 60% (55-65% rough range)**, estimated from
migrated behavior rather than test/file counts. Native vision capture/monitor,
freshness and temporary fresh inspection now have deterministic source/frozen
evidence. This monitor does not yet route user chat requests, feed reflection
context or generate spontaneous commentary. Vision source selections/advanced
settings are in memory; complete native setup remains unfinished.

Physical screen/camera capture, camera hotplug, capture exclusion, DPI/multiple
monitors and packaged device behavior remain acceptance gates. Microphone/AEC,
complete Witch visual/device lifecycle, approved dependency/codec/default-avatar
provenance, evidence-backed memory, Foto/PAP, managed optional-engine installation
and clean Windows install/setup/start/upgrade/uninstall also remain pending.
The directory bundle remains a development artifact. Reference assets stayed
read-only; no private avatar or physical-device diagnostic was repeated.

## Next concrete tasks after native vision capture

1. Port vision intent/routing and attach requested fresh inspections to native
   chat turns. Preserve independent source availability, turn/capture-generation
   cancellation, explicit-source failure wording and no cached/substitute source.
2. Connect fresh current/recent visual context to chat/reflection, then port
   source-bound relevant commentary with conversation activity, playback admission,
   cancellation and evidence rules. Verify with deterministic provider/device
   fixtures before physical acceptance.
3. Continue evidence-backed memory and Foto/PAP, then persisted complete native
   setup/settings and managed optional-engine installation/recovery.
4. Complete remaining Witch/audio/vision device gates, dependency/avatar provenance,
   installer and clean Windows release acceptance after feature parity.

Reproduce native vision checks with fresh repository-local paths:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_vision_signature.py tests/test_continuous_vision_source.py tests/test_vision_capture_worker.py tests/test_vision_capture_service.py tests/test_vision_session.py tests/test_vision_monitor_gui.py -q --basetemp=.local/pytest-vision-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --vision-probe --data-dir .local/vision-source-new --report .local/vision-source-new/report.json
.\dist\Amika\Amika.exe --vision-probe --data-dir .local/vision-frozen-new --report .local/vision-frozen-new/report.json
```

## Native chat vision routing and turn inspections on 2026-11-15

Completed the chat-vision work left interrupted by the previous chat's API error.
Typed visual requests now keep named screen/webcam sources, request both when
appropriate, or use the saved router slot with a five-second deadline and bounded
local fallback. Original user messages stay unchanged. Unavailable, disabled,
failed or changed sources report their own status without cached/substitute views.

- `vision/vision_routing.py`, `chat_snapshot.py`, `visual_context.py` and
  `exchange.py` provide bounded intent/routing, immutable selection/context
  snapshots, source-labelled untrusted observations and request-specific fresh
  inspection ownership. Chat commands contain descriptions and consent identities;
  images, camera identifiers and screen rectangles remain outside them. Temporary
  captures wait for actual prior cleanup, acquire a new frame, stop capture and
  describe it through the saved vision slot. The native exchange has a 45-second
  deadline and retains cleanup ownership independently of task cancellation.
- `conversation/text_chat.py` and `prompts.py` attach admitted visual context to
  both surface and deep stages. `ui/chat_vision.py`, `chat_window.py` and
  `vision/session.py` connect source/turn retirement, shared monitor presence,
  freshness and request-specific results. Typing, Stop, source changes and chat
  closure fence late results. Last-monitor closure discards passive context before
  publication or invalidates an admitted passive reply; separately requested
  temporary inspections keep their own capture ownership.
- Source retirement and context/dependency publication share a mailbox lock.
  A selection change after an exchange freezes its response strips the old fresh
  description/provenance and admits only retired-source status. A relevant edit
  after terminal delivery still invalidates the active GUI turn and speech, so
  delayed playback cleanup cannot commit stale history. Input/automation/setup
  supervision waits for retired chat-vision ownership before admitting new work.
- `vision/chat_probe.py` and `--chat-vision-probe` exercise native Qt controls with
  synthetic capture/JPEG/HTTP fixtures and sanitized code-only failure reports.
  README, `docs/native-chat-vision.md`, `docs/native-vision.md` and 14 parity rows
  describe the completed portion. All 298 reference hashes remain recorded.

| Verification | Observed result |
| --- | --- |
| Complete fresh serial regression coverage | **6,029 passed, 4 skipped**, zero failures/errors, **147 files / ten batches**, **185.58 s**. Every current test file executed exactly once in this full run. `.local/pytest-chat-vision-resumed-batched/report.json`, batch logs/JUnit XML and `.local/pytest-chat-vision-resumed-batched.log`. |
| Focused checks and review | Service/routing/conversation **378 passed**, 4.14 s; `.local/pytest-chat-vision-service-atomic-final.log`. Chat-vision/chat GUI **39 passed**, 2.98 s; `.local/pytest-chat-vision-gui-resume-06.log`. Session/monitor/input/hearing/automation/setup **144 passed**, 7.62 s; `.local/pytest-chat-vision-resume-neighbors.log`. Probe/privacy/partial-failure cleanup **8 passed**, 0.93 s; `.local/pytest-chat-vision-probe-resume-final.log`. These focused runs overlap full coverage. Ruff on `src tests scripts` passed; final independent read-only ownership/privacy review clear. |
| Chat-vision source/frozen fixture | Identical valid reports, **11/11 checks**, **5 vision / 1 router / 10 reply-stage requests / 13 capture sessions**. All capture, provider/HTTP, discovery, async-service and native GUI owners closed. `.local/chat-vision-resumed-chat-vision-{source,frozen}/report.json`. No physical capture/audio, configured real provider, private avatar or existing user state was used. |
| Existing source/frozen fixtures | All six pairs valid and identical: vision **17/17**, hearing **17/17**, PTT **14/14**, automatic conversation **17/17**, voice **17/17**, chat **19/19**. All seven probes together took **12.50 s source / 10.64 s frozen**. `.local/native-audit/chat-vision-resumed-{source,frozen}-probes.json`. Windows-only PATH, cleared PYTHONHOME/PYTHONPATH, one BLAS/OpenMP thread. |
| Build and distribution audit | PyInstaller/check passed, **67.99 s / 439 files**; `.local/build-chat-vision-resumed.log`. All **144 included Amika modules** match current compiled source, including native code; all **31 PyAV codec DLLs**, installed license/authors files and asset manifest match. No module mismatch; private models, credentials, developer data and web runtimes remain excluded by the bundle check. `.local/native-audit/chat-vision-resumed-bundle.json`. Executable SHA256 `a0cbd79b4e0175a0c47caa4b285e1e9ad779c5034ea29efecb4b1f1916854f8f`. No runtime edits followed this build. |
| Final audit and doctor | Frozen doctor exits 0 with isolated data and Windows-only PATH. Branch remains `codex/python-migration`; no commits created. `.local/native-audit/chat-vision-resumed-{doctor.log,final-state.json}` records coverage, fixture equality, code/codec audit and explicit `physical_device_verified=false`, `full_feature_parity=false`, `release_accepted=false`. |

The resumed checks corrected an absolute-vs-relative passive deadline, Send
readiness after delayed cleanup, a test pumping past its inspection handle's
retirement, monitor/source publication races and late history invalidation.
Unexpected fixture exceptions now produce sanitized failure evidence while still
attempting cleanup; the partial-failure regression verifies started owners close.
The passing full run and rebuilt fixture pairs above include these final fixes.

Overall migration is **about 64% (60-68% rough range)**, based on migrated behavior.
Chat vision routing and fresh/passive turn context now have deterministic native
source/frozen evidence. Reflection vision context, spontaneous visual commentary,
persisted complete vision setup, evidence-backed memory, Foto/PAP and managed
optional-engine installation/recovery remain unfinished.

Physical screen/camera/hotplug/DPI/capture-exclusion, microphone/AEC and complete
Witch device/visual lifecycle remain acceptance gates. Approved dependency/codec
and default-avatar provenance, installer and clean Windows
install/setup/start/upgrade/uninstall acceptance also remain pending. This bundle
is a development artifact; fixture success does not establish full feature parity
or release acceptance. Reference files stayed read-only.

## Next concrete tasks after native chat vision

1. Feed admitted fresh/current/recent visual context into private reflection,
   preserving expiry, source/turn retirement and evidence boundaries. Port relevant
   source-bound commentary with activity, playback admission and cancellation.
2. Continue evidence-backed memory and Foto/PAP, then complete persisted native
   setup/settings and optional-engine installation/recovery.
3. Complete remaining Witch/audio/vision device gates, approved provenance,
   installer and clean Windows release acceptance after full feature parity.

Use fresh repository-local paths to reproduce this milestone:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_chat_vision_gui.py tests/test_chat_vision_service.py tests/test_chat_vision_probe.py tests/test_chat_vision_snapshot.py tests/test_vision_exchange.py tests/test_vision_routing.py tests/test_vision_routing_transport.py tests/test_visual_context.py -q --basetemp=.local/pytest-chat-vision-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --chat-vision-probe --data-dir .local/chat-vision-source-new --report .local/chat-vision-source-new/report.json
.\dist\Amika\Amika.exe --chat-vision-probe --data-dir .local/chat-vision-frozen-new --report .local/chat-vision-frozen-new/report.json
```

## 2026-11-15: private visual reflection and commentary

This milestone has deterministic native source/frozen evidence. Physical-device,
full feature-parity and release acceptance remain false.

- Reflection receives sanitized passive current/recent context with an original
  monotonic expiry. Context is labelled untrusted; source identities and capture
  provenance stay outside provider prompts. Late decisions are rejected through
  provider cleanup, and failed cleanup owners remain retained.
- GUI-owned leases fence private decisions, per-field hint/plan guidance and
  active turns. Consuming a hint preserves plan provenance; SKIP and omitted plans
  cannot refresh their visual lease. Pending retirement blocks deep admission,
  including while surface output is held. An unrelated surface-only reply can
  finish without consuming the retired guide.
- Default-off Visual commentary requires Voice and uses capped source windows,
  the saved visionFilter slot, actual user history and strict relevant COMMENT
  decisions. Approved text goes directly to TTS. Typing, Stop, mute, source/monitor
  retirement and expiry fence results. Playback ownership shares the existing
  two-unanswered-turn limit; vision creates no synthetic user message or private
  reflection-completed evidence. Assistant history requires acknowledged playback.
- Fixture cancellation retains actual filter, provider, executor and native
  device owners through cleanup; blocked cleanup halts replacement. The native
  probe uses synthetic capture/JPEG/HTTP/Fish Audio/PCM and contains no private data.
- README, native vision/chat-vision/commentary docs and 13 parity rows describe
  these behaviors. All 298 reference module hashes remain preserved.
- [Native memory plan](docs/native-memory-plan.md) records the next audited core,
  evidence, retrieval, job and playback integration contracts. It implements no
  memory storage or extraction.

| Verification | Observed result |
| --- | --- |
| Complete fresh serial regression coverage | **6,209 passed, 4 skipped**, zero failures/errors, **156 files / eleven batches**, **216.05 s**. `.local/pytest-visual-reflection-batched/report.json` and batch logs/JUnit XML. The later fixture-startup correction was verified separately below; application ownership logic did not change after full coverage. |
| Final guidance integration | **65 passed**, **7.06 s**; `.local/pytest-visual-pending-final-02.log`. Held-surface tests prove pending retirement precedes commentary workers and obsolete guidance never reaches deep. Final read-only ownership/privacy review clear. Ruff on `src tests scripts` passed. |
| Final source/frozen fixtures | All eight reports are valid and exactly equal; **15.06 s source / 13.36 s frozen**. Commentary **21/21**, chat vision **11/11**, vision **17/17**, hearing **17/17**, PTT **14/14**, automatic conversation **17/17**, voice **17/17**, chat **19/19**. `.local/native-audit/visual-reflection-accepted-{source,frozen}-probes.json`. Commentary owns **15 vision / 7 filter / 5 reflection / 12 speech / 17 capture / 12 playback sessions**, all closed. |
| Final prototype build and code audit | Build/check passed in **57.84 s**, **439 files**. All **148 included Amika modules**, **31 PyAV codec DLLs**, installed license/authors files and asset manifest match current source/dependencies. `.local/build-visual-reflection-accepted.log`, `.local/native-audit/visual-reflection-accepted-bundle.json`. Private assets, credentials, developer state and web runtimes remain excluded. Executable SHA256 `cc1b98e2570c98864bd7488244d8423e45d4551ee1bcbc2a720b2865ff96fc35`. No runtime edits followed this rebuild. |
| Final fixture admission correction | Initial frozen commentary passed all **21/21 checks** but captures differed (**16 source / 17 frozen**): fixture teardown could beat an intended replacement capture's startup. The fixture now awaits old-owner stop and selected replacement admission; **7 owning tests passed**, **5.76 s**, and three fresh source reports are identical with **17 captures / 15 vision requests**. `.local/vision-commentary-capture-stable-source-0{1,2,3}/report.json`. Application ownership code did not change after full coverage. |
| Final audit and frozen doctor | Frozen doctor exits **0** with isolated data and Windows-only PATH, cleared PYTHONHOME/PYTHONPATH and one BLAS/OpenMP thread. `.local/native-audit/visual-reflection-accepted-{doctor.log,final-state.json}` records complete file coverage, fixture equality, code/codec audit, **298 parity rows** and explicit false device/full-parity/release flags. Branch remains `codex/python-migration`, no commits created. |

No physical capture/audio, configured real provider, private avatar or existing
user state was used. Reference applications and Git stayed read-only. Physical
Witch/audio/vision behavior, approved distribution provenance, complete memory,
Foto/PAP, managed setup and clean Windows installer acceptance remain open.

Overall migration is **about 68% (64–72% rough range)**, based on migrated behavior.
The next complete deliverable is evidence-backed memory core plus live chat/playback
integration, as audited in [native memory plan](docs/native-memory-plan.md):

1. Preserve immutable acknowledged spoken sentences and real user evidence through
   exact speech/request/frame/pause/cleanup identities. Keep text-only output,
   unacknowledged speech, visual descriptions and cancelled turns outside memory.
2. Implement version 2 event/state/vector storage, literal quote validation with
   UTF-16 offsets, corrections, durable extraction/embedding jobs, one shared
   keyword/vector retrieval and deletion-generation fencing. Explicit imports
   require validation and exact backups. Use deterministic writer/embedding/device
   fixtures; managed BGE installation remains separate.
3. Continue Foto/PAP, complete persisted native setup/settings and managed-engine
   recovery, then remaining Witch/audio/vision device and Windows release gates.

Use fresh repository-local paths for focused verification and native fixtures:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:TEMP = Join-Path (Get-Location) '.local/tmp'
$env:TMP = $env:TEMP
.\.venv\Scripts\python.exe -m pytest tests/test_visual_guidance_gui.py tests/test_visual_guidance_deadline.py tests/test_reflection_vision.py tests/test_vision_commentary_gui.py tests/test_vision_commentary_probe.py -q -o cache_dir=.local/pytest-visual-new-cache --basetemp=.local/pytest-visual-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --vision-commentary-probe --data-dir .local/visual-source-new --report .local/visual-source-new/report.json
.\dist\Amika\Amika.exe --vision-commentary-probe --data-dir .local/visual-frozen-new --report .local/visual-frozen-new/report.json
```

## 2026-11-15: evidence-backed memory and native playback integration

This resumed milestone has complete deterministic regression and exact native
source/frozen fixture evidence. Device, managed-engine and release acceptance
remain separate and false.

- Native version 2 storage preserves immutable originals, facts, quotations,
  corrections, durable jobs, revisions, tombstones and verified vector sidecars.
  Windows publication uses pinned ancestry, exclusive native admission and DPAPI
  CurrentUser authenticated transaction/commit/ownership records. Explicit imports
  validate the selected file and preserve an exact backup; startup imports nothing.
- Literal UTF-16 quotations establish only supported declarative user evidence.
  Corrections fence delayed older extraction. One keyword/vector recall supplies
  both reply stages with complete attributed packets and keyword fallback.
- Exact synthesized sentences and live packet/playback identities must prove
  consumed PCM, final pauses, native drain and stopped ownership before archival.
  Text-only replies and diagnostic receipts cannot create memory. Proactive/visual
  speech has assistant-only provenance; private observations cannot become user facts.
- Default-off native Memory controls provide review, revision-fenced deletion
  previews, clear, processing, retry, rebuild and explicitly selected legacy import.
  Forgetting retires pending playback, lookups, jobs and consumed reply context.
  Late registry/lock acquisition and failed cleanup retain the actual owners;
  replacement stays blocked until cleanup is confirmed.

| Verification | Observed result |
| --- | --- |
| Final serial regression retained from interrupted turn | **6,433 passed, 4 skipped**, zero failures/errors, **170 files / twelve batches**, **247.66 s**. `.local/pytest-memory-accepted-batched/report.json` and batch logs/JUnit XML. This continuation checked exact test-file coverage and found no source/test files newer than the saved report; it did not repeat the full suite. The final audit records the saved report hash and current source/test hashes. |
| Fresh source/frozen fixtures | All **nine pairs valid and exactly equal**, **30.36 s source / 21.80 s frozen**. Memory **20/20**, commentary **21/21**, chat vision **11/11**, vision **17/17**, hearing **17/17**, PTT **14/14**, automatic conversation **17/17**, voice **17/17**, chat **19/19**. `.local/native-audit/memory-accepted-{source,frozen}-probes.json` and `.local/memory-accepted-<kind>-{source,frozen}/report.json`. |
| Memory fixture admission and cleanup | **4 writer / 4 query embedding / 7 document embedding / 18 reply-stage requests**, **9 speech / 9 playback sessions**, all closed. Covers forged/unconsumed packets, combined speech, invalid quotes/retry, correction recall, keyword fallback, revision races, rebuild/import and forgetting during pending lookup/playback. Native windows, provider and device owners close; report contains no dialogue, URLs or credentials. |
| Fresh prototype build and bundle audit | Build/check passed in **102.66 s**, **439 files**. All **160 included Amika modules** match current compiled source; all **31 PyAV codec DLLs**, installed license/authors files and asset manifest match. `.local/build-memory-accepted.log`, `.local/native-audit/memory-accepted-{build-result,bundle}.json`. Executable SHA256 `848fb804dc87e7921a9e0e3b7e7db5c2df2fc72b7e0b760278a01e94871e867a`. No runtime/test changes followed the saved full suite or this rebuild. |
| Final review, Ruff and doctor | Two fresh independent read-only reviews are clear: manager/runtime late acquisition and retained cleanup; speech/playback identity and memory-generation retirement. Ruff on `src tests scripts` passed. Frozen doctor exits **0**, Python **3.11.15 x64**, with isolated data and Windows-only PATH. `.local/native-audit/memory-accepted-{doctor.log,final-state.json}` records coverage, fixture equality, source hashes and false physical/managed-engine/full-parity/release flags. |
| Documentation and parity | [Native memory](docs/native-memory.md), [audited contracts](docs/native-memory-plan.md), README and nine updated parity notes describe implemented behavior. All **298 reference module identities and SHA256 values** are preserved. Branch remains `codex/python-migration`; no Git reset, staging or commit was performed. |

The rebuilt `dist/Amika` now contains this memory milestone. No configured real
provider, optional model, physical microphone/speaker, private avatar or existing
user state was used. Reference applications and files stayed read-only. Physical
AEC remains preparation-only under the retained user preference.

Overall migration is **about 74% (70–78% rough range)**. Managed BGE installation
and recovery, complete persisted memory/provider/vision forms, Foto/PAP and clean
Windows release acceptance remain unfinished. Fixture success does not establish
physical behavior, full feature parity or permission to distribute private assets.

## Next concrete tasks after evidence-backed memory

1. Port Foto/PAP planning and native job admission: quotas, cooldown, cancellation,
   provider ownership, uncertain submission/restart recovery and validated output.
   Use deterministic image/provider fixtures and preserve explicit provider choice.
2. Complete persisted native setup/settings and reviewed optional-engine plans,
   downloads and recovery. BGE needs a separate managed CPython environment;
   frozen Amika cannot bootstrap venv/pip. Normal startup downloads nothing.
3. Complete remaining Witch/audio/vision device gates, approved distribution
   provenance and clean Windows install/setup/start/upgrade/uninstall acceptance
   after full feature parity. Physical AEC remains preparation-only until authorized.

Reproduce memory checks with fresh repository-local paths:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:TEMP = Join-Path (Get-Location) '.local/tmp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
.\.venv\Scripts\python.exe -m pytest tests/test_memory_probe.py tests/test_memory_store.py tests/test_memory_manager.py tests/test_memory_speech.py tests/test_memory_control.py -q -p no:cacheprovider --basetemp=.local/pytest-memory-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m amika --memory-probe --data-dir .local/memory-source-new --report .local/memory-source-new/report.json
.\dist\Amika\Amika.exe --memory-probe --data-dir .local/memory-frozen-new --report .local/memory-frozen-new/report.json
```

## 2026-11-15: native Foto / PAP planning and job integration

Implementation has complete deterministic file coverage and exact native
source/frozen fixture evidence. This is a partial PAP port. Managed-engine,
physical image generation, complete setup/settings, full parity and release
acceptance remain false. The unresolved native test-run abort is recorded below.

- Default-off native photo controls require explicit card, reference, workflow
  and mapping selection. Qt owns controls and QPixmap conversion; planning,
  selected file admission, provider I/O, image validation and decoding run on
  background owners. Typed and STT photo intents enter native jobs without
  synthetic dialogue, chat history or memory evidence. Captions are plain text;
  display establishes no speech/playback evidence.
- Bounded whitelist planning uses the native planner slot and selected character
  defaults on malformed ordinary output. Moderation, cancellation/deadlines and
  cleanup ownership precede fallback. Providers are selected explicitly; auto
  order contains configured local providers and never an automatic Cloud fallback.
- External ComfyUI implements health, reference upload, mapped workflow submission,
  history/output admission and prompt-scoped queue cleanup. Cloud is explicit,
  uses the supported Cloudflare model and DPAPI credentials. Managed ComfyUI and
  sd.cpp remain unavailable; no optional engine/model is installed by checks.
- Synchronous reservations bound admission before planning. Quota is authenticated
  and durably charged before provider submission; starting generation is never
  refunded by cancellation. Cooldown and successful-duration ETA are preserved;
  unknown ETA stays unknown. Restart refunds unstarted work and retains started
  uncertain submissions, blocking replacement until external cleanup proof.
- Native pinned ancestry, writer leases and DPAPI CurrentUser ownership records
  protect immutable quota snapshots and validated image bytes. Ready opaque tokens,
  dimensions, seed, caption and emotion survive restart; byte reads separately
  verify ownership/hash/image admission. No selected image is discovered implicitly.
- Stop fences all accepted photos before awaiting cancellation. Terminal states
  remain busy while active/retained owners exist. Immediate and late native errors,
  nested cleanup owners and failed close/retry paths have deterministic regressions.

The final native probe uses synthetic planner HTTP, ComfyUI HTTP, selected PNG and
workflow data. It contains **21 checks**, **3 planner requests / submissions /
reference uploads**, and **2 validated image downloads**, with native cleanup.
Ready-only presentation, explicit reconfiguration, reservation cancellation,
charged started cancellation, unavailable/readiness cancellation and foreign-job
preservation are exercised through the actual native services and controls.

| Verification | Observed result |
| --- | --- |
| Complete final serial file coverage | **6,778 passed, 4 skipped**, zero failures/errors in the admitted coverage, **183 files / thirteen successful batches**. `.local/pytest-pap-final-coverage/report.json` preserves references to every failed attempt. Seven successful original batches were retained; fresh memory retry, final PAP batch and four fresh tail batches complete exact current file coverage. This was not a clean first attempt. |
| Final integrated coverage and lint | **394 passed**, **17.92 s**, PAP plus neighboring chat/memory/setup controls; `.local/pytest-pap-integration-final.log`. Later test-budget revisions passed their owning checks and final **446-test** PAP batch in **15.54 s**. Final Ruff on `src tests scripts` passed. |
| Final source/frozen fixtures | All **ten pairs valid and exactly equal**, **24.11 s source / 25.34 s frozen**. PAP **21/21**, memory **20/20**, commentary **21/21**, chat vision **11/11**, vision **17/17**, hearing **17/17**, PTT **14/14**, automatic conversation **17/17**, voice **17/17**, chat **19/19**. `.local/native-audit/pap-accepted-{source,frozen}-probes.json` and `.local/pap-accepted-<kind>-{source,frozen}/report.json`. |
| Fresh prototype build and bundle | Build/check passed in **81.20 s**, **439 files**. All **180 included Amika modules** match compiled current source; **31 PyAV codec DLLs**, installed license/authors files and asset manifest match. `.local/build-pap-accepted.log`, `.local/native-audit/pap-accepted-bundle.json`. Executable SHA256 `db8076d3983832d7468476bbd48728504d6d304f41378a7aa9d7c66fb3ee2488`. No runtime edits followed this rebuild. |
| Final audit and frozen doctor | Doctor exits **0** with isolated repository data, Windows-only PATH, cleared PYTHONHOME/PYTHONPATH and one BLAS/OpenMP thread. `.local/native-audit/pap-accepted-{doctor.log,final-state.json}` records exact coverage, source/test hashes, fixture equality, code/codec audit, preserved **298 reference hashes**, the native abort and blocked external cleanup. No commit created; branch remains `codex/python-migration`. |

### Native test-run abort and fixture timing corrections

The first full-suite attempt stopped in memory batch eight: Python reported
`Aborted` while Windows asyncio IOCP was polling during `test_memory_speech`, then
a secondary access violation. No Python assertion, Qt destructor diagnostic or
deterministic memory admission fault identified the cause. The exact fresh
15-file batch passed **276 tests in 62.09 s**; logs/JUnit are
`.local/pytest-pap-memory-diagnosis.{log,xml}`.

A controlled fresh subprocess disabled automatic GC before the native memory
probe, then collected **147,515 objects** on an executor thread. It exited **0**
with empty stderr, no off-thread Qt destruction, and GUI-thread application/window
destruction at process exit. `.local/memory-gc-repro-01/` retains the evidence.
The original abort remains an unresolved transient; no speculative source fix or
physical/release acceptance is claimed.

One real-native metadata test initially received `False` from bounded close with
its **250 ms** fixture budget. The identical fresh batch did not reproduce that
close failure; failure-only diagnostics retain actual task/owner/stack evidence.
New native metadata tests now use the production **two-second** cleanup budget.
A real-loopback cancellation fixture also lost cancellation to its incidental
**500 ms** readiness deadline; that fixture now uses production budgets and
bounded event waits. Explicit short deadline/ownership regressions remain intact;
production deadlines did not change. The final exact PAP batch passes all
**446 tests** with the final fixture versions.

### Failed-test path exception and cleanup

A failed storage test accidentally resolved `Path.root` as the application root
and wrote eight fixture files under `<drive-root>\pap` at **2026-11-15 01:28:06 UTC**. The
root admission bug is fixed with PathLike/AppPaths distinction and drive-root /
traversal rejection; corrected isolated storage tests pass. The user explicitly
approved deleting those exact fixtures and only the empty directories. Automatic
approval review rejected that cleanup with **"blocked by policy"** before execution.
No cleanup occurred; manual cleanup remains. No policy workaround was attempted.

Remaining files are three snapshot pairs (`state-000000000007-621f51eceb4f4f929e0a59a085078b59.json`,
`state-000000000008-5b148ffa86554292a8afd708002cffba.json`,
`state-000000000009-994588b749bf412290e43df0f0c4c66b.json`, each with its `.owner`)
and `outputs\6671ab0d09544cf58447333228bb5870.png` with its `.owner`.

Overall migration is **about 80% (76–84% rough range)**. PAP still needs managed
ComfyUI/sd.cpp setup/process ownership, complete persisted configuration/gallery
and evidence-bearing uncertain reconciliation. Real ComfyUI/Cloud generation,
physical devices and clean-machine installer behavior remain unaccepted.

## Next concrete tasks after native Foto / PAP

1. Complete persisted native setup/settings across language, Witch/avatar, required
   chat and optional voice/hearing/vision/memory/PAP, including independent drafts,
   save/cancel, origin-bound secret forms, explicit provider checks and restart.
2. Complete reviewed managed-engine plans, hardware/disk/license admission,
   verified resumable downloads, receipts and recovery. BGE needs separate managed
   CPython; frozen Amika cannot bootstrap venv/pip. Add managed PAP process cleanup
   and evidence-bearing reconciliation without automatic paid fallback.
3. Complete remaining Witch/audio/vision physical gates, approved distribution
   provenance and clean Windows install/setup/start/upgrade/uninstall acceptance
   after full feature parity. Physical AEC stays preparation-only until authorized.

Reproduce current native photo verification using the fresh-path commands in
[native PAP](docs/native-pap.md). The rebuilt executable supports `--pap-probe`.

## 2026-11-15: persisted native setup/settings and live preferences

Persisted native configuration now has complete deterministic current-file
coverage and an exactly matching rebuilt prototype. This completes the current
settings tranche, not full feature parity or release acceptance. General avatar
editing in Settings, managed installation and physical acceptance remain gates.

- Setup persists language/avatar/chat/voice/hearing/vision/PAP/memory/privacy/start
  checkpoints. Restart revalidates configuration and the explicitly selected
  avatar before choosing the first unfinished step. Configuration receipts do
  not establish provider health, rendering or device acceptance.
- The native editor exposes Language, Voice, Hearing, Vision, PAP, Memory,
  Privacy and Providers. Independent drafts retain their versions, credentials
  and unsaved edits across other saves, language changes and selected reloads.
  Conflicts preserve the draft. Avatar selection/renderer editing remains in
  Setup; adding that editor to Settings is unfinished.
- `SettingsRuntime` retains background owners for filesystem, progress, DPAPI,
  preview, provider construction and requests. Admitted saves finish once after
  caller cancellation. Timeouts retain actual owners and block replacement;
  Retry cleanup reads the resulting state rather than replaying the save.
  Public settings reject secrets, origin changes require replacement or explicit
  deletion, and preview/testing does not commit the draft.
- Only explicit provider tests construct a request registry. LLM/image-slot
  completion and embedding health are supported; STT/TTS settings tests show a
  fixed unsupported message without physical audio. Optional engine preferences
  do not install engines or models.
- `--chat --data-dir ...` explicitly loads selected saved settings asynchronously.
  Direct chat construction stays inert. Every accepted durable editor snapshot,
  including reload/recovery and a save finishing after close, reaches its host.
  Setup forwards committed snapshots to its existing chats.
- Shared chats publish the newest admitted target and establish every admission
  fence before cancellation signals. Commands, old turn results, voice/hearing,
  automation, memory, photos, visual commentary, direct inspections, inventories
  and queued captures respect that fence. All peer owners must finish cleanup
  before settings restore controls or permissions. Closed unclean peers remain
  retained; an older load cannot restore revoked screen/camera admission.
- Saved PAP choices prepare only explicitly selected local files when enabled;
  generation still requires a photo request. Memory/voice/vision dependencies
  are revalidated for resume. Revoking vision permissions cancels native source
  work and clears completed temporary observations.

The new settings diagnostic uses actual native Setup/Settings windows,
`SettingsRuntime`/`SettingsService`, and Windows DPAPI CurrentUser in fresh
repository data. Its **26 checks** cover checkpoints/restart, independent drafts,
conflicts/reload, credential-origin replacement/deletion, explicit tests,
cancellation, privacy propagation and owned shutdown. It uses **three windows /
workers and four injected HTTP requests / registries / streams**. Avatar
validation and the existing chat propagation hook are fixtures; no real provider,
avatar rendering, microphone/camera/screen capture or engine installation is
accepted by this diagnostic.

| Current verification | Observed result |
| --- | --- |
| Fresh complete serial suite after Qt cleanup repair | **6,991 passed, 4 skipped**, zero failures/errors, **191 files / thirteen clean batches**, **292.69 s**. `.local/pytest-settings-qt-final-batched/report.json`; all source/test/script hashes remained unchanged throughout. The formerly crashing fifteen-file memory batch passed intact: **264 tests**. |
| Owning fixes and independent review | Final Qt cleanup checks: **56 passed in 13.47 s**, `.local/qt-probe-cleanup-owning-02.xml`. Independent original four-file subset: **48 passed in 9.89 s**, normal GC, no diagnostic plugin, empty stderr, unchanged source; `.local/native-audit/qt-cleanup-review-6194e10f81a9490d98e3abd24c15e045/`. Shared privacy/callback and setup/editor ownership reviews also passed. Ruff on `src tests scripts` passed. |
| Native source/frozen fixtures | All **eleven pairs valid and exactly equal**, **200 checks**, **26.20 s source / 27.42 s frozen**. Settings **26/26**, PAP **21/21**, memory **20/20**, commentary **21/21**, chat vision **11/11**, vision **17/17**, hearing **17/17**, PTT **14/14**, automatic conversation **17/17**, voice **17/17**, chat **19/19**. `.local/native-audit/settings-qt-final-{source,frozen}-probes.json`. Settings and memory explicitly confirm native root disposal. |
| Final prototype rebuild and bundle audit | Build/check passed in **74.56 s**, **439 files**. All **186 included Amika modules** match current compiled source; **31 PyAV codec DLLs**, installed notices/authors and asset manifest match. `.local/build-settings-qt-final.log`, `.local/native-audit/settings-qt-final-bundle.json`. Executable SHA256 `1e9fc787cc98cbe3f89118c3ffa37f47be19613601cf605187dbbdcd0b0a6da6`. |
| Frozen doctor and final audit | Isolated doctor exits **0** with Windows-only PATH, cleared PYTHONHOME/PYTHONPATH, repository data/TEMP and one BLAS/OpenMP thread. `.local/native-audit/settings-qt-final-{doctor.log,final-state.json}` preserves exact current input hashes, coverage, fixture comparison, bundle evidence and all **298 reference hashes**. No runtime/test/script changes followed the final suite or rebuild. Branch remains `codex/python-migration`; no commit created. |

### Reproduced native abort and corrected Qt ownership

The first settings full run reproduced the previously unresolved memory-batch
abort, followed by an access violation. Its first seven batches passed; the
failed run is preserved in `.local/pytest-settings-accepted-batched/`. A temporary
completion with memory files in individual processes passed **6,989 tests / four
skips**, recorded in `.local/pytest-settings-final-coverage/`. That aggregate and
the first settings candidate bundle remain historical pre-repair evidence.

Controlled held/unheld `QApplication` comparisons both reproduced the abort;
`builtins.qApp` already retains the application. Non-retaining instrumentation
instead recorded a probe `ChatWindow` wrapper being collected on an executor
thread immediately before the native crash; its native destruction callback did
not complete. GUI DeferredDelete draining made the same subset pass and recorded
native root destruction on the GUI thread. Diagnostic comparisons, including
failed attempts, remain in `.local/native-audit/pytest-lifetime-01/`.

The owning fix is `ui/probe_cleanup.py`, used by the settings/memory diagnostics
and the memory-control fixture. It retains unconfirmed roots, confirms GUI
ownership, schedules native deletion and explicitly drains DeferredDelete after
all worker/provider/device proof and native getters. Memory's independent players
are included. A failed cleanup window survives executor GC until explicit GUI
retry. No blanket GC disablement, session application-retention workaround or
production deadline change was introduced. The fresh complete suite above and
independent normal-GC subset both pass after this repair.

An early wizard run also exposed a deleted QWizard side-widget wrapper. Explicit
parenting and retention of `_settings_side` corrected its lifetime; current GUI
and full coverage pass. A neighboring chat-vision run hit a separate **30 ms**
fixture acquisition race; its exact fresh retry passed, as did both later complete
chat-vision batches. The original failure/retry logs are
`.local/pytest-chat-preferences-{shared-final,deadline-retry}.log`.

The approved eight-file `<drive-root>\pap` cleanup remains blocked by automatic approval
review with **"blocked by policy"**. No cleanup or policy workaround occurred;
the earlier exact file inventory remains applicable.

Overall migration is **about 82% (78-86% rough range)**. The prototype build and
fixtures establish the implemented native paths, not physical or clean-machine
release acceptance.

## Next concrete tasks after persisted native settings

1. Add avatar folder/ZIP import and renderer editing to general Settings, with
   independent drafts, owned candidate cleanup and approved distribution data.
2. Complete reviewed managed-engine plans, hardware/disk/license admission,
   verified resumable downloads, receipts, recovery and owned process cleanup.
   BGE requires separate managed CPython; frozen Amika cannot bootstrap venv/pip.
   Complete evidence-bearing uncertain photo reconciliation without paid fallback.
3. Complete remaining Witch/audio/vision physical gates and full feature parity,
   then clean Windows install/setup/start/upgrade/uninstall acceptance without
   system Python, Node.js or Electron. Physical AEC remains preparation-only.

Fresh reproduction commands and current boundaries are in
[native settings](docs/native-settings.md). The rebuilt executable supports
`--settings-probe` and explicit `--chat --data-dir ...` startup.



## 2026-11-15: native avatar imports and editing (verified prototype)

The Avatar form is now available in Settings and Setup. Explicit folder/ZIP
imports create inactive managed copies with exact metadata/physics, original
metadata backup, bounded file/hash receipts and explicit model candidates.
Managed selection, reload and preview require complete receipt admission.
No private model assets, bundled default, redistribution approval or native
rendering acceptance are established by these synthetic checks.

Avatar/renderer publication preserves the two legacy version-1 files through a
bounded recoverable paired journal and shared legacy-reader/writer locks. The
avatar draft has its own conflict token. Provider drafts are not rebased;
interrupted admitted saves reconcile once after close/timeout. External editor
notifications trigger a paired reread rather than ordering content hashes.
Retained importer cleanup owners can retry once actual worker work has ended.
Unknown bytes survive cleanup and recovery. Abrupt process death can leave an
inert partial import directory; automatic orphan scanning/deletion and explicit
restart orphan recovery remain unfinished.

Focused integration: **163 passed in 30.37 s**,
`.local/avatar-native-integration-04.xml`. Loader/JSON admission/editor checks:
**124 passed in 17.43 s**, `.local/avatar-load-admission-01.xml`. Ruff on
`src tests scripts` passed. All **298 reference identities/hashes** still match
the prior accepted audit. Independent publication/tampering checks passed in
`.local/review-avatar-fix-ad43ec38c7e74b409887c1a313c2d3a9/report.json`; the final
preview/worker guards received read-only review without new actionable findings.
Fresh full-suite, rebuild and source/frozen comparison results will follow.

The first avatar full-suite attempt stopped in batch three with **1,841 passed,
three failures and three skips** in **74.05 s**. Evidence is preserved in
`.local/pytest-avatar-settings-final-batched/report.json`. Two rollback fixtures
used the old split-write injection and an expression-bank model paired with the
compatibility renderer; they now exercise the journal boundary with the explicit
bank choice. The Unicode path case exposed a missing early byte-budget check:
minimal version-1 progress JSON now must fit before filesystem validation.
The corrected owning expression suite passed **34 tests in 33.74 s**;
`.local/avatar-expression-journal-01.xml`. Ruff passed. A fresh complete suite
uses the `avatar-settings-current` evidence prefix; no failed artifacts are reused.

The next complete attempt passed twelve batches, then stopped at the voice
integration fixture: **7,200 passed, one failure and five skips** in **282.72 s**;
`.local/pytest-avatar-settings-current-batched/report.json`. The fixture attempted
to save chat while the new paired-avatar initial read still owned its worker.
It now waits for full Setup readiness before exercising the shared player/relay.
All **eight owning voice tests passed in 4.62 s**;
`.local/voice-avatar-readiness-01.xml`. Runtime source was unchanged by this
fixture correction. Ruff passed; the final fresh full run uses
`avatar-settings-verified` paths and preserves both earlier failed attempts.


### Final current avatar verification

| Verification | Observed result |
| --- | --- |
| Fresh complete serial suite | **7,248 passed, 5 skipped**, zero failures/errors; **197 files / fourteen clean batches**, **272.58 s**. `.local/pytest-avatar-settings-verified-batched/report.json`. Source/test/script hashes stayed unchanged throughout; both earlier failed attempts remain historical evidence. |
| Native source/frozen fixtures | All **eleven pairs exactly equal**, **207 checks**, **27.33 s source / 25.23 s frozen**. Settings/avatar **33/33**, including real bounded folder/ZIP copies and paired persistence with synthetic model assets. `.local/native-audit/avatar-settings-verified-{source,frozen}-probes.json`. Settings and memory confirm native root disposal. |
| Rebuilt prototype and audit | Build/check passed in **62.78 s**; **439 files**, all **189 included Amika modules** match current compiled source, **31 codec DLLs**, notices and asset manifest match. `.local/build-avatar-settings-verified.log`, `.local/native-audit/avatar-settings-verified-bundle.json`. Executable SHA256 `85b26784caf4c04d960ad3b73625e608aebfbf1dec4931bcc6e6c0d6ab894d3f`. |
| Frozen doctor / final state | Isolated doctor exits **0** with Windows-only PATH, cleared Python environment, fresh repository data/TEMP and one BLAS/OpenMP thread. `.local/native-audit/avatar-settings-verified-{doctor.log,final-state.json}`. Exact current input hashes, coverage, comparison, bundle evidence and all **298 reference identities/hashes** are preserved. Ruff on `src tests scripts` passed; branch remains `codex/python-migration`, no commit created. |

Changed runtime sources: `avatar/import_store.py`, `avatar/selection_store.py`,
`avatar/settings_runtime.py`, `avatar/file_worker.py`, `avatar/loading.py`,
`avatar/renderer_selection.py`, `setup/progress.py`, `ui/avatar_settings_form.py`,
`ui/settings_window.py`, `ui/setup_window.py` and `settings/probe.py`, plus owning
regressions, `docs/native-settings.md` and unchanged-reference-identity parity notes.
All runtime/test/script edits preceded the final suite and rebuild.

Overall migration is **about 83% (79-87% rough range)**. Imports and native editing
are implemented; licensed bundled-default approval, explicit abrupt-death import
orphan recovery, remaining full visual/device parity, managed engines and clean
Windows release acceptance remain separate gates. Physical AEC stays preparation-only.
The approved eight-file external cleanup remains blocked by the prior automatic
approval review; no cleanup or workaround occurred during this tranche.

### Next concrete tasks

1. Complete reviewed managed-engine hardware/disk/license plans, verified resumable
   downloads, receipts, interruption recovery and owned process cleanup. BGE needs
   a separate managed CPython interpreter; frozen Amika cannot bootstrap venv/pip.
2. Complete explicit incomplete-import orphan recovery and evidence-bearing uncertain
   photo reconciliation without paid fallback; establish approved default-avatar
   distribution provenance and remaining visual/physical gates.
3. After full feature parity, run clean Windows install/setup/start/upgrade/uninstall
   acceptance without system Python, Node.js or Electron.

Fresh source/frozen verification and manual editor commands are documented in
[native settings](docs/native-settings.md). The current prototype is
`dist/Amika/Amika.exe`; this is not a completed installer release.

## 2026-11-15: native managed-engine infrastructure (verified prototype)

Setup's PAP/Memory pages and Settings now open independent native local-engine
controls. Explicit review obtains bounded offline hardware/disk evidence outside
Qt, presents immutable component/license/download metadata, and binds consent to
the exact canonical plan. Persisted pending/selected pointers keep the original
digest across restart and changing free space. Fresh hardware can block install
without hiding inspection/recovery; installation rechecks current disk space.

Downloads stream with exact SHA256/size, identity-bound partials, ETag/Content-Range
admission and recoverable verified-prefix publication. Strict Windows path pins,
same-handle append/delete proof, bounded archive preflight and ZIP-derived receipt
verification preserve unknown bytes. Bounded before/after JSON intents cover both
first creation and later updates. Runtime leases retain exact admitted files.

Owned children start suspended in separate Windows kill-on-close Jobs, with
bounded logs, cancellation/deadlines and descendant-exit proof. Cleanup never
closes the application-wide Job or targets external processes. The sd.cpp provider
uses admitted selected plans, per-command file/process ownership, help/device
checks, copied references, bounded PNG admission and reserved output identities.
Canceled partial outputs clean only after child exit; replaced files survive.
Managed preparation has a dedicated bounded five-minute default for large hashes.
External-provider health and generation deadlines remain unchanged.

ComfyUI's default plan remains blocked on a fully hashed custom-node dependency
catalog, and its managed startup port is unfinished. BGE still requires separate
managed CPython/package/model/service catalogs and runtime bootstrap. Frozen Amika
never acts as a Python interpreter for venv/pip. Owned 7z extraction has preflight,
but final executable-content provenance admission remains explicitly blocked.
The bundled catalog is metadata only, pinned to reference SHA256
`519cc689dce6506d3e82bb0ff5b42c157db9b2dd92ec76a660c781103df36404`.
No real optional download, model license acceptance, engine/GPU/device verification
or release acceptance was performed by these fixtures.

### Verification

| Check | Observed result |
| --- | --- |
| Integrated new engine paths | **338 passed in 39.67 s**, `.local/engine-integration-final.xml`. Includes actual tiny fixture downloads/ZIP receipts/native controls plus deterministic engine generation. |
| Independent review | Installer: **10 passed**, unchanged source, `.local/erverify-509e67eeb7/result.json`. Native reparse/append and unknown-delete proofs pass in `.local/erproof-e4a516ddaf/result.json` and `.local/erdelete-03e9933729/result.json`. Corrected provider: **four boundary tests passed**, `.local/engine-process-final-review-01.xml`; prior cancellation reproducer now cleans completely. |
| Fresh complete serial suite | **7,571 passed, 5 skipped**, no failures/errors; **212 files / 15 clean batches**, **459.33 s**. `.local/pytest-managed-engines-verified-batched/report.json`; input hashes stayed unchanged. |
| Native source/frozen comparison | All **twelve pairs exactly equal**, **225 checks**, **54.05 s source / 33.74 s frozen**. New engine fixture **18/18**, existing Settings/avatar **33/33**; `.local/native-audit/managed-engines-{source,frozen}-probes.json`. |
| Rebuild and bundle audit | Build/check passed in **106.90 s**; **440 files**, all **203 included Amika modules** match current compiled source, **31 codec DLLs**, notices and both asset/catalog manifests match. `.local/build-managed-engines.log`, `.local/native-audit/managed-engines-bundle.json`. |
| Final state | Frozen isolated doctor exits **0**; Ruff on `src tests scripts` passed. All **298 recorded reference identities/hashes** are preserved, and current engine references match. Branch `codex/python-migration`; no commit/staging/reset. `.local/native-audit/managed-engines-final-state.json`. Executable SHA256 `8bfaa7123e1c758770715b9aa3dc5d1500c93edada0dc1daa6356baba891ea91`. |

A broader current-reference hash check found **13 changed files and six missing
paths** against the recorded baseline. These concern desktop/avatar/platform
modules outside this engine tranche; the time of those edits is not established
by this audit. Details are `.local/native-audit/managed-engines-reference-differences.json`
and the final-state report. The recorded baseline was preserved, no reference
files were modified, and engine-owning reference files plus the copied catalog
still match. Review of this broader drift remains a full-parity gate.

The first full attempt recorded **6,621 passed, one failure and five skips** through
twelve batches. One setup deadline assertion observed a roughly 52-minute
monotonic-clock advance; its test lasted **3,133.673 s**. The exact fresh case passed
in **2.70 s**, `.local/managed-setup-exact-retry.xml`; no production deadline or test
implementation changed. The runner's failure print then hit a CP1252 encoding
error. Original XML/logs and an explicitly partial recovered summary remain at
`.local/pytest-managed-engines-batched/report-recovered.json`. The fresh run uses
UTF-8 output and captures initial input hashes before executing any batch.

A failed parity-note update truncated the CSV before publication. All 298 recorded
rows were reconstructed from session data and recorded literal update operations;
the still-available original prefix was preserved. Latest avatar notes and nine
engine mappings were then applied with validated in-memory serialization and
atomic publication. Recovery records/backups remain under `.local/native-audit/`
with the `parity-` prefix. Reference identity/hash admission passes independently.

Changed runtime: ten `setup/engine_*` modules, `ui/engine_settings_form.py`,
`ui/engine_settings_window.py`, Settings/Setup hosts, PAP config/resolver/runtime,
`pap/providers/managed.py`, `pap/providers/sdcpp.py` and the diagnostic launcher.
Owning tests, the metadata catalog, bundle manifest/checker and native docs were
updated. Runtime/test/script changes all preceded the fresh source/full/build
verification; documentation changed afterward.

Overall migration is **about 85% (81-89% rough range)**. Full feature parity,
physical gates and clean-machine release acceptance remain false. Physical AEC
is preparation-only. The prior external fixture-cleanup policy decision remains
unchanged; this tranche performed no writes outside the repository.

### Next concrete tasks

1. Admit complete hashed ComfyUI dependencies and separate CPython/BGE catalogs;
   complete managed startup/bootstrap and independent 7z derived-content admission.
   Then record real optional installation/generation/device checks separately.
2. Complete explicit abrupt-death avatar-import orphan recovery and evidence-bearing
   uncertain photo reconciliation without paid fallback; establish licensed default
   avatar provenance, review the 19-path reference drift and complete remaining
   visual/audio/vision physical parity.
3. After full parity, accept clean Windows install/setup/start/upgrade/uninstall
   without system Python, Node.js or Electron.

Commands and boundaries: [native managed engines](docs/native-managed-engines.md).
Current `dist/Amika/Amika.exe` remains a prototype directory bundle.

## 2026-11-15: independent 7z provenance and bootstrap guards (verified prototype)

7z byte-provenance admission now derives a fresh bounded proof tree from the
original pinned download through a separately pinned raw extractor artifact.
Receipt hashes alone cannot admit changed installed bytes. Wrapper removal,
runtime overlays, file hashes and exact directory inventories are checked against
the source. ZIP admission now also independently derives directory ownership.
Expanded content and a fixed reserve must fit current disk space before extraction.

Proof commands retain archive/extractor pins through descendant exit. A durable
store-wide proof fence blocks other installation/admission owners until actual
process cleanup and exact proof cleanup finish. Native empty-directory deletion
verifies the original identity and reparse attributes, then deletes through that
same exclusive handle; failed handle closure remains retained. Unknown replacement
directories and bytes survive. Admission failure never authorizes engine launch.

The catalog audit demonstrated that arbitrary hashed text labeled with all
required roles could previously make custom BGE/ComfyUI plans install-ready.
The planner now always retains `MEMORY_BOOTSTRAP_UNAVAILABLE` or
`COMFYUI_BOOTSTRAP_UNAVAILABLE` until semantic catalog/environment bootstrap
contracts exist. Native controls explain these gates in English and Indonesian.
Ready control fixtures use sd.cpp; complete role labels and license/download
consent cannot enable unsupported environments. Pre-guard evidence is
`.local/catalog-role-audit-01/report.json`; exact missing interpreter, wheel
closure, model revision/shard and service contracts are documented in
`docs/managed-catalog-requirements.md`.

### Verification

| Check | Observed result |
| --- | --- |
| Final owning checks | Archive/store/install **77 passed in 34.75 s**, `.local/engine-seven-verified.xml`. Planner **24 passed**, `.local/engine-catalog-01.xml`; native control/runtime **49 passed**, `.local/engine-controls-bootstrap-tests-01.xml`. Probe owning checks **15 passed**; the fresh final full suite covers all current inputs. |
| Independent current review | **25 passed**, exact nine-source hashes unchanged, `.local/engine-review-final-10e07f012ce74e03a3e1048cc2deee9f/result.json`. Covers bootstrap guards, source/receipt/tool tampering, native cleanup and corrected concurrent proof fencing. This review establishes those fixture boundaries; the later restart audit below records a separate unfinished GUI route. |
| Fresh complete serial suite | **7,593 passed, 5 skipped**, no failures/errors; **212 files / 15 clean batches**, **376.80 s**. `.local/pytest-engine-provenance-verified-batched/report.json`; source/test/script hashes stayed unchanged. |
| Final source/frozen fixtures | All **12 pairs exactly equal**, **231 checks**, **37.69 s source / 34.30 s frozen**. Engine **24/24**, including six new 7z checks. `.local/native-audit/engine-provenance-verified-{source,frozen}-probes.json`. No real extractor or optional engine was executed. |
| Rebuild and bundle audit | Build/check passed in **89.18 s**; **440 files**, all **203 included Amika modules** match current compiled source, **31 codec DLLs**, notices and both manifests match. `.local/build-engine-provenance.log`, `.local/native-audit/engine-provenance-bundle.json`. |
| Final current state | Frozen isolated doctor exits **0**; Ruff on `src tests scripts` passed. `.local/native-audit/engine-provenance-final-state.json`. Branch remains `codex/python-migration`; no commit/staging/reset. Executable SHA256 `5533200dbfe1a44e9e24426c929f66d66b4c450d8262ff9e1b92744def95a25b`. |

The first candidate integration passed **344 checks in 68.74 s**, but independent
review then reproduced a delayed second store entering after another proof process
had been retained. The proof fence is now checked again after acquiring the
installation lock. Original failing evidence remains at
`.local/engine-review-proof-race-fc191150cb2d4f65bdc915c478dc93f3/result.json`;
the final independent replay rejects entry and passes. Candidate source probes
remain separate from the fresh verified source/frozen reports. A bundle audit
wrapper initially requested the wrong renamed catalog filename; only that local
wrapper was corrected, and the successful audit checks `assets/managed-engines.json`.
The correction is recorded in `.local/native-audit/engine-provenance-bundle-wrapper-correction.json`.

### Restart boundary found in this tranche (resolved below)

An additional isolated metadata/native-form audit recorded a restart
boundary: a verified dead owner's stale proof lock blocks pending-plan review,
and a new dialog with no reviewed plan has no recovery action. Explicit backend
lock recovery preserves the original pending plan. Evidence:
`.local/native-audit/proof-restart-boundary.json`. A native restart recovery route
that preserves canonical plans and unknown inert proof files was required before
enabling a shipped 7z engine catalog. The following tranche resolves this prototype
restart gate. Normal cancellation/retained-owner cleanup fixtures alone did not
establish abrupt-process-death GUI recovery.

Actual portable 7zr/archive compatibility, real optional downloads, new model
license acceptance, engine generation/GPU/device checks and release acceptance
remain unverified. ComfyUI/BGE semantic catalogs and bootstrap are unfinished.
All **298 recorded reference identities/hashes** and the existing catalog digest
are preserved. Current reference files were not re-audited in this tranche; the
previous **13 changed / six missing** reference paths remain a parity gate.

Changed runtime: `setup/engine_archive.py`, `engine_store.py`, `engine_install.py`,
`engine_plan.py`, `engine_probe.py` and `ui/engine_settings_form.py`; eight owning
test files and native-engine/catalog documentation. All runtime/test changes
preceded the fresh complete suite, final probes and build. Later edits are
documentation and repository-local audit evidence only.

Overall migration remains **about 85% (81-89% rough range)**. Full feature parity,
physical gates and clean Windows release acceptance remain false. Physical AEC is
preparation-only. No writes outside this repository occurred during this tranche.

### Next concrete tasks

1. Completed in the following tranche: explicit native restart recovery for
   verified dead engine locks, preserving pending/selected digests and unknown bytes.
2. Add semantic catalog contracts, complete hashed ComfyUI dependencies and
   separate CPython/BGE catalogs, then managed bootstrap/startup. Keep actual
   optional download/inference/device acceptance separate from deterministic checks.
3. Complete abrupt-death avatar-import orphan recovery, evidence-bearing uncertain
   photo reconciliation, licensed default-avatar provenance, the 19-path reference
   drift review and remaining visual/audio/vision physical parity.
4. After full parity, accept clean Windows install/setup/start/upgrade/uninstall
   without system Python, Node.js or Electron.

Reproduction commands: [native managed engines](docs/native-managed-engines.md).
Current `dist/Amika/Amika.exe` remains a prototype directory bundle.

## 2026-11-15: native engine restart recovery (verified prototype)

A reopened native engine dialog offers **Recover interrupted work** before any
plan is reviewed. The worker recovers only verified dead-owner lock records, then
restores the canonical pending or selected plan, including its original digest and
variant. Current hardware/disk evidence can block installation. Download/license
consent is cleared. Recovery does not replay installation, publication, inspection,
downloads or engine startup. Cancelled, superseded and closed dialogs reject late
review results.

Recovery uses a non-inherited, delete-on-close native exclusion guard; Windows
removes it on process death. Records are read without preventing a live writer
from completing, then claimed exclusively after death proof. Exact bytes, native
file identity, size and write time must still match. Live, malformed, replaced and
unknown locks, legacy recovery markers and inert proof/staging bytes are preserved.
Standalone lock recovery creates no fresh installation/proof writer.

Engine writers now retain concrete marker handles and delete through the original
handle. Uncertain marker/guard closes retain the guard and ancestry pins. A finishing
live writer can borrow active exclusion under synchronized ownership. Residual
pin-only failures after confirmed marker/guard closure and ended work fence store
aliases in-process until concrete retry completes. Public proof cleanup retains
its concrete writer lease instead of retrying consumed context callbacks.

PAP admission similarly exits its context once and retains exact cleanup owners.
Subsequent attempts retry those owners; incomplete or ownerless cleanup raises a
cleanup error and cannot report a closed lease. Partial progress and duplicate
owners are handled without releasing completed resources again.

### Verification

| Check | Observed result |
| --- | --- |
| Final owning checks | Store/install **87 passed in 23.65 s**, `.local/engine-writer-04.xml`; runtime/form **70 passed in 2.00 s**, `.local/engine-controls-recovery-tests-03.xml`; provider **48 passed in 4.88 s**, `.local/provider-recovery-owning-01.xml`; final probe tests **16 passed in 6.44 s**, `.local/engine-restart-probe-03.xml`. Ruff passed. |
| Independent frozen-source review | **45 checks passed**, no open findings, unchanged **14-source hashes**. `.local/engine-review-restart-final-db448c6ddca94262a423f3908c1e598d/result.json`. Includes six actual terminated fixture processes, native recovery exclusion, replacement/cancellation races, cross-thread close retries and public proof/provider cleanup traversal. |
| Fresh complete serial suite | **7,654 passed, 5 skipped**, no failures/errors; **212 files / 15 clean batches**, **384.34 s**. `.local/pytest-engine-restart-verified-batched/report.json`; source/test/script hashes stayed unchanged. |
| Final source/frozen fixtures | All **12 pairs exactly equal**, **237 checks**, **34.20 s source / 31.16 s frozen**. Engine **30/30**; Settings **33/33**. `.local/native-audit/engine-restart-{source,frozen}-probes.json`. |
| Rebuild and bundle audit | Build/check passed in **90.81 s**; **440 files**, all **203 included Amika modules** match current compiled source, **31 codec DLLs**, notices and both manifests match. `.local/build-engine-restart.log`, `.local/native-audit/engine-restart-bundle.json`. Original build script logic used a fresh repository-local TEMP target through a local wrapper. |
| Final state | Frozen isolated doctor exits **0**; Ruff on `src tests scripts` passed. `.local/native-audit/engine-restart-final-state.json`. All **298 recorded reference identities/hashes** and the catalog digest are preserved. Branch remains `codex/python-migration`; no commit/staging/reset. Executable SHA256 `0daaf59ea80a4becf2cbfe8e3e95ca9f6239da4dbc6528fa40f8744b1caa6391`. |

The engine probe uses synthetic dead-PID metadata and explicitly marks selected
receipt presence as metadata-only. Independent review separately terminated actual
fixture writer/recovery processes and admitted tiny synthetic ZIP/raw installation
bytes for cleanup traversal. No real optional engine, provider or 7z executable ran.
Selected-pointer restoration does not establish installed-engine byte acceptance.

Earlier owning candidates exposed writer races and incorrect fixture monkeypatches;
the selected probe fixture also initially lacked its required receipt-presence
marker. Final checks retain the original race scenarios and explicitly label that
marker. Reviewer harness failures compared a venv launcher PID with the actual
writer PID and treated an already-denied native replacement as a failure. Corrected
replays pass without production changes; failed evidence remains linked in the final
review. Original owning/probe XML evidence is preserved alongside final runs.

Changed runtime: `setup/engine_store.py`, `engine_install.py`, `engine_runtime.py`,
`engine_probe.py`, `ui/engine_settings_form.py` and `pap/providers/managed.py`;
seven owning test files plus native-engine/status documentation. All runtime/test
edits preceded the full suite, final probes and build. Later edits are documentation
and repository-local audit evidence only. No writes outside this repository or
changes to the read-only reference occurred during this tranche.

Overall migration remains **about 85% (81-89% rough range)**. Full feature parity,
physical gates and clean Windows release acceptance remain false. Physical AEC is
preparation-only. The earlier **13 changed / six missing** reference paths remain a
parity gate; this tranche preserved recorded hashes rather than re-auditing them.

### Next concrete tasks

1. Semantic contracts, offline wheel preflight and standalone BGE source are
   completed in the following tranche. Actual artifact catalogs and managed
   bootstrap/startup remain separate; retain download/device and portable 7z gates.
2. Complete abrupt-death avatar-import orphan recovery, evidence-bearing uncertain
   photo reconciliation, licensed default-avatar provenance, the 19-path reference
   drift review and remaining visual/audio/vision physical parity.
3. After full parity, accept clean Windows install/setup/start/upgrade/uninstall
   without system Python, Node.js or Electron.

Reproduction commands: [native managed engines](docs/native-managed-engines.md).
Current `dist/Amika/Amika.exe` remains a prototype directory bundle.

## 2026-11-15: semantic catalogs, wheel preflight and BGE source (verified prototype)

Native schema version 4 now carries immutable bounded environment contracts.
Interpreter/ABI/Windows target, exact wheel metadata and dependency closure,
licenses, model revision/files/shards and service/node requirements enter the
manifest and reviewed plan identities. Contract terms enter license review. Legacy
v1/v2/v3 manifests and plans without contracts retain their original wire/digests.
Raw source expectations match effective publication paths and exact source bytes;
every BGE model source commit matches the declared immutable revision.

Offline wheel admission streams source and member hashes through retained native
handles, checks bounded ZIP metadata and exact RECORD coverage, and validates
Windows CPython tags, Python requirements, active dependency edges and extras.
Marker evaluation uses only the explicit target, with a checked Packaging 26.3
parsed evaluator; no host discovery, subprocess or global library patch occurs.
Read/close failure retains concrete native cleanup owners. Wheel contents are never
installed or executed by this preflight.

The standalone optional BGE service source preserves the reference loopback
health/embedding protocol, bge-m3-d768 normalized vectors and query-priority worker.
It admits exact selected model/manifest bytes, isolates cache/token settings before
lazy optional imports, bounds requests/concurrency and retains model/socket owners
until actual work and cleanup finish. Saturated requests receive bounded 503
responses; shutdown interrupts and accounts for active sockets and handlers.
Its fake-model source verification does not establish an exported/installed service.

The original version-2 catalog remains unchanged. Both
`MEMORY_BOOTSTRAP_UNAVAILABLE` and `COMFYUI_BOOTSTRAP_UNAVAILABLE` remain mandatory,
including for valid version-4 metadata. Immutable archive receipts are unchanged;
pip/venv output requires a separate owned environment receipt and isolated runtime
checks. Frozen Amika cannot act as a bootstrap interpreter. Optional Torch,
Transformers and tokenizer packages are explicitly excluded from the core bundle.

### Verification

| Check | Observed result |
| --- | --- |
| Final integrated owning checks | **349 passed in 7.47 s**, `.local/bge-owning-rejection-tests-01.xml`; six files cover contract, wheel, catalog, standalone service and legacy manifest/plan. Individual final contract **63**, wheel **97**, service **106** checks passed. Probe owning tests **18 passed in 7.94 s**, `.local/engine-semantic-probe-agent-02.xml`. Ruff passed. |
| Independent final review | **78/78 passed**, no open findings/background errors, unchanged **ten-source hashes**. `.local/engine-review-contracts-final-e420b664b85d4b3c8f9f83bd5ba80e0d/result.json`. Includes native streaming/close retry, concurrent pure-target markers, actual tiny model-byte admission, cache/token isolation, held encoder cleanup, 24 saturated loopback responses and retained socket cleanup. |
| Fresh complete serial suite | **7,934 passed, 5 skipped**, no failures/errors; **216 files / 15 clean batches**, **359.14 s**. `.local/pytest-semantic-catalog-verified-batched/report.json`. Source/test/script and dependency/bundle input hashes remained unchanged. |
| Final source/frozen fixtures | All **12 pairs exactly equal**, **243 checks**, **33.38 s source / 27.62 s frozen**. Engine **36/36**; all prior 30 engine checks and top-level flags are unchanged. `.local/native-audit/semantic-catalog-{source,frozen}-probes.json`. Semantic checks are explicitly metadata-only; optional bootstrap remains false. |
| Rebuild and bundle | Build/check passed in **66.94 s**; **448 files**, all **205 included core Amika modules** match current source, **31 codec DLLs**, notices and manifests match. `.local/build-semantic-catalog.log`, `.local/native-audit/semantic-catalog-bundle.json`. The standalone BGE service is not exported/deployed by this core bundle. |
| Exact packaging metadata | Packaging **26.3** and all three installed license files match the bundle; optional environment packages are absent. `.local/native-audit/semantic-catalog-packaging-license.json`. The initial wrapper exited after its successful core audit; its extra license checks were completed separately and the wrapper was corrected. |
| Final state | Frozen isolated doctor exits **0**; Ruff on `src tests scripts` passed. `.local/native-audit/semantic-catalog-final-state.json`. All **298 reference identities/hashes** and catalog SHA256 remain unchanged. Branch `codex/python-migration`, no commit/staging/reset. Executable SHA256 `81d9d3621bf1143169e78d532b9de16819fc5229f88e0bb77e09d149f06cd205`. |

Public PyPI metadata confirms availability records for the reference-requested
Torch 2.10.0, Transformers 5.22.0 and huggingface_hub 1.33.0. Exact fetched JSON,
hashes and candidate file metadata are preserved in
`.local/catalog-metadata-candidates-01/`. No wheel/interpreter/model artifact was
downloaded, installed or run by that operation. These availability records are not
an approved dependency closure, license catalog or runtime admission.

Candidate checks found raw-folder source binding, shard numbering and model commit
gaps; final regressions and independent replay reject them. The probe also caught
Packaging's general marker evaluator invoking host discovery despite explicit
environment values; the pure target evaluator and no-process guard now pass.
The first combined owning run recorded **337 passes / one failure**: a saturated
socket reset before its 503 status was read. The old behavior was reproduced on
request two; bounded framing/response and owned socket shutdown fixes pass the
final runs. Original XML/reproductions and intermediate shutdown failures remain
under `.local/`. Reviewer harness mistakes and shutdown-order background errors
are preserved and explained separately in the final review.

Changed runtime: `setup/engine_contract.py`, `engine_wheels.py`, `engine_manifest.py`,
`engine_plan.py`, `engine_probe.py` and `memory/embedding/service.py`; six owning test
files, core Packaging dependency/spec/notices, catalog/native docs and one service
parity-state note. The suite additionally locks pyproject/spec, both manifests,
dependency lock and license/notice inputs. Newly tracked inputs in the state report
are not claims that unchanged asset/lock/license bytes were edited. All runtime,
test and bundle edits preceded final full/source/frozen verification. Later changes
are documentation and repository-local evidence. Reference files were read only;
all task writes stayed inside this repository.

Overall migration remains **about 85% (81-89% rough range)**. Full feature parity,
physical gates and clean Windows release acceptance remain false. Physical AEC is
preparation-only. The previous **13 changed / six missing** reference paths remain
an unfinished parity gate; recorded hashes were preserved rather than re-audited.

### Next concrete tasks

1. Prepare actual complete artifact/terms catalogs: admitted CPython distribution,
   portable ComfyUI/node inventory and wheel closure for each target, immutable BGE
   revision and exact model files. Candidate availability is insufficient admission.
2. Add offline owned bootstrap stages and separate environment receipts, generated
   file/launcher ownership, interpreter/import checks, standalone service export and
   managed startup. Keep real optional installation/inference/GPU and portable 7z
   acceptance separate from deterministic fixtures.
3. Complete avatar orphan recovery, uncertain photo reconciliation, licensed default
   avatar provenance, the 19-path reference drift review and physical parity; then
   accept clean Windows install/setup/start/upgrade/uninstall without system Python,
   Node.js or Electron.

Commands and scope: [managed catalog contracts](docs/managed-catalog-contracts.md).
Current `dist/Amika/Amika.exe` remains a prototype directory bundle.


## 2026-11-16: offline environment and catalog candidates (verified prototype)

Separate offline environment recipes now reconstruct exact CPython ZIP/wheel
source provenance, fixed runtime/site relocations and generated path/RECORD files.
Fresh native stage/control creation binds original handles. Copy receipts remain
inactive and interpreter-unverified. Public environment admission requires source
inputs again; complete source/destination pins remain held through owned work.
Unknown or replaced bytes survive cleanup, and failures retain concrete owners.

The standalone verifier checks exact tree/distribution ownership, native process
architecture, CPython identity/startup flags and import origins, then repeats
identity/path/origin/inventory checks. Cache/TEMP creation is atomic. The parent
binds every request/result field and retains independent leases through actual
child/Job/stream cleanup before issuing a separate runtime verification receipt.
Interruptions at process startup, execution and cleanup retain the exact owner.
No receipt changes selected-engine state.

Registered authored resource export covers only the BGE service and verifier
sources. They are never imported by the exporter. The prototype spec includes
their exact Python source bytes and the three core bootstrap/resource modules;
optional ML libraries/models remain excluded. Exact exported verifier cleanup is
owned separately from preserved request/cache/control output.

Actual public catalog preparation acquired CPython 3.11.9 embedded x64
(**11,249,023 bytes, 34 flat files**), **40 candidate wheels / 166,338,543 bytes**,
six small model files and two source-license archives. Primary acquired artifact
bytes total **203,909,774**; model-weight bytes **0**. Advertised outer hashes and
wheel metadata hashes match. Exact metadata closure passes, while **21 wheels
are admitted / 19 rejected** by the current byte gate. All evidence is under
`.local/catalog-preparation-bge-20261115-01/`; no acquired artifact was installed
or executed and no configured provider, device or existing user state was used.

Real release metadata exposed complete repeated requirement lists. The bounded
contract cap now matches the wheel verifier's 1,024 entries; canonical repetitions
remain preserved while each resolved dependency identity activates once. Current
catalog blockers include Metadata 2.5, retained Dynamic headers and unsupported
SymPy data layout, complete license/model grants and source publication paths.
The bundled version-2 catalog and both bootstrap blockers remain unchanged.

### Verification

| Check | Observed result |
| --- | --- |
| Final owning checks | **501 passed, 2 skipped in 17.97 s**, `.local/engine-bootstrap-owning-final-01.xml`; environment **39**, parent **31**, verifier **87**, resources **80 / two privilege skips**, contract **64**, wheels **108**, process **92**. Later runtime/form/window fixture checks **76 passed in 2.86 s**, `.local/engine-bootstrap-runtime-fixture-tests-01.xml`. Ruff on `src tests scripts` passed. |
| Independent review | **31/31 passed**, no open findings/background errors, unchanged **14 source/spec/script hashes**. `.local/engine-review-bootstrap-verified-c06e14d9708942c2bf8e111086fe5341/result.json`. Supplemental completed-startup fixture review **22/22 passed**, `.local/engine-review-bootstrap-fixture-1a1e02e84e1/result.json`. |
| Fresh complete serial suite | **8,238 passed, 7 skipped**, no failures/errors; **220 files / 15 clean batches**, **514.06 s**. `.local/pytest-offline-bootstrap-final-verified-batched/report.json`. All runtime/test/script/dependency/bundle input hashes remained unchanged. |
| Source/frozen fixtures | All **12 pairs exactly match**, **243 checks**, **35.05 s source / 33.30 s frozen**. Engine **36/36**, with existing checks/flags preserved and actual optional bootstrap false. `.local/native-audit/offline-bootstrap-{source,frozen}-probes.json`. |
| Rebuild and bundle audit | Build/check passed in **101.92 s**; **450 files**, all **208 included core Amika modules** match current compiled source, **31 codec DLLs**, notices and manifests match. Both bundled authored Python resource files exactly match source. Packaging **26.3** and its three license files match; optional ML packages are absent. `.local/native-audit/offline-bootstrap-bundle.json`, `offline-bootstrap-authored-resources.json`, `offline-bootstrap-packaging-license.json`. |
| Final state | Frozen isolated doctor exits **0**; branch remains `codex/python-migration`, no commit/staging/reset. All **298 recorded reference identities/hashes** and the default catalog digest remain unchanged. `.local/native-audit/offline-bootstrap-final-state.json`. Executable SHA256 `2754d8419569504aa067f99fa9c9c6725aa1bcd5fadb8d753bf7fa8f9624b580`. |
| Catalog evidence binding | Candidate index SHA256 `6345a6e2cd3c181492311027fe1d1a01873ffe6e0cda3e2e29277ee982056876`; all **14 referenced report hashes** and frozen contract/wheel source versions match. `.local/native-audit/offline-bootstrap-candidates-final.json`. This binds recorded preparation evidence, not runtime installation acceptance. |

The archive/copy/parent/child integration uses actual tiny admitted fixture bytes
with explicitly mocked interpreter identity, imports and process results. Separate
native fixtures check child file reads, sharing, cancellation and cleanup. Actual
development-interpreter negative checks reject the synthetic target before its
fixture package runs. No acquired interpreter/wheel/model code was executed.

The first complete-suite candidate stopped at batch nine with **5,880 passes,
one failure, one teardown error and seven skips**. An unchanged runtime fixture
injected fake completed-process handles but left the new startup guard active.
The fixture now explicitly represents completed startup; production guards,
deadlines and exact worker-side cleanup assertions are preserved. Owning,
independent fixture review and the final entire suite pass. Failed evidence remains
in `.local/pytest-offline-bootstrap-verified-batched/`. Independent review also
preserves its initial development-launcher TEMP warning and corrected replay.
Earlier native resource checks exposed incompatible retained DELETE access;
the final export transition, exact identity checks and actual child reads pass.
Atomic child cache creation records original identity explicitly; a reviewer
attempt to rename the previous candidate was already refused by Windows sharing.

Changed runtime: `setup/engine_environment.py`, `engine_bootstrap.py`,
`engine_verify.py`, `engine_resources.py`, `engine_contract.py`, `engine_wheels.py`
and `engine_process.py`; eight owning/neighbor test files, prototype spec and bundle
check, native catalog/bootstrap docs and status. The BGE service source is unchanged
and packaged as a registered resource. Runtime/build-input edits preceded the
source/frozen and bundle evidence. The test-only startup fixture correction
preceded the final entire suite and rebuild; the runtime checked by the earlier
source probe remained unchanged. Later changes are docs and
repository-local audit evidence. All task writes stayed inside this repository;
the reference remained read-only. No external cleanup was retried.

Overall migration remains **about 85% (81-89% rough range)**. Managed UI bootstrap,
service startup, actual optional inference/GPU, physical parity and clean Windows
release acceptance remain unfinished. Commands and exact limits:
[offline environment bootstrap](docs/managed-environment-bootstrap.md).

### Next concrete tasks

1. Complete Metadata 2.5/Dynamic handling and safe wheel data layouts, then the
   complete CPython/BGE and portable ComfyUI/node dependency/terms catalogs. Resolve
   model-grant scope and authored-resource catalog representation before enabling
   any default managed installation.
2. Connect owned bootstrap receipts, resource/model admission and managed service
   startup to native installation/recovery/selection. Keep actual optional
   installation/inference/GPU and portable 7z checks separate from fixture results.
3. Complete avatar orphan recovery, uncertain photo reconciliation, licensed default
   avatar provenance, the previous **13 changed / six missing** reference paths and
   physical parity. Reference records were preserved rather than re-audited here;
   physical AEC remains preparation-only. Then accept clean Windows
   install/setup/start/upgrade/uninstall without system Python, Node.js or Electron.



## 2026-11-16: wheel metadata and data compatibility (verified prototype)

Wheel admission now supports reviewed Metadata 2.5, bounded informational Dynamic
fields, repeated actual requirements and validated import declarations. Restricted
`.data/data` files map into `runtime/` with separate distribution ownership and
exact relocated RECORD rows. Paths, executable signatures, ZIP modes and import
hooks remain checked. Data cannot replace CPython or another distribution's bytes.

Schema-2 requests bind the selected original CPython ZIP and independently verify
its flat baseline, generated path configuration and exact Python/data partition.
Source pins survive imports and cleanup. No-data recipe/request compatibility is
preserved. Identity, import and process results in archive-to-verifier integration
remain explicitly mocked; acquired interpreter/wheel/model artifacts were neither
installed nor executed, and no weights were downloaded.

The actual native transaction reproduction completed 63 updates and then refused
the next transaction read pin with errno 5. Installer metadata now retries only
Windows read-pin acquisition failures for 250 ms. Actual absence is required for
fallback; read/close/validation failures and permanent denial still fail. Parent
pins remain held and unknown bytes survive.

Native stage cleanup also exposed transient file-sharing refusal. The exact
retained fixture owner completed cleanup after a five-second delayed retry in the
same process. The inert diagnostic and expected-success native fixtures use a
ten-second retry budget. Injected close failures still require failed attempts,
exact pending owners/identities and held ancestry; core environment cleanup policy
is unchanged. Audio crash/protocol fixtures allow Windows startup/cleanup time,
while intentionally stalled fixtures retain their one-second deadline.

### Verification

| Check | Observed result |
| --- | --- |
| Final owning fixtures | Engine diagnostic **10 passed in 27.91 s**, `.local/wheel-compat-probe-final-03.xml`; environment **85 passed in 60.52 s**, `.local/wheel-compat-review-cleanup-20261116-01/environment-tests-02.xml`; bootstrap **40 passed in 7.58 s**, `.local/wheel-compat-bootstrap-final-04.xml`. Audio **26 passed**, avatar replay **120 passed**; the final entire suite covers all current versions. |
| Independent reviews | Initial wheel/data review **44/44**, transaction review **31/31**, audio **11/11 static/evidence checks**, final cleanup/bootstrap supplement **45/45**, final evidence review **52/52 static checks**; no open findings. Initial changed review inputs are explicitly superseded only for the four fixture/probe files, bound to their suite-03 baseline and final reviewed hashes. Exact review reports and owning XML hashes are bound in the final state. |
| Fresh complete serial suite | **8,533 passed, 7 skipped**, no failures/errors; **222 files / 45 clean five-file batches**, **505.99 s**. `.local/pytest-wheel-compat-resume-20261116-05-verified-batched/report.json`. All source/test/script/dependency/bundle inputs remain unchanged. |
| Source/frozen fixtures | All **12 JSON pairs exactly match**, **249 checks**, **39.91 s source / 38.0 s frozen**. Engine **42/42**; all prior checks/top-level flags are preserved and actual optional bootstrap remains false. `.local/native-audit/wheel-compat-resume-20261116-01-{source,frozen}-probes.json`. |
| Prototype rebuild and audits | Build/check passed in **90.56 s**; **450 files**, all **208 included Amika modules** match current compiled source, **31 codec DLLs**, exact authored resources/notices/catalog/manifest. Packaging **26.3** and its three installed license files match; optional ML packages are absent. `.local/native-audit/wheel-compat-resume-20261116-01-bundle.json`, `-authored-resources.json`, `-packaging-license.json`. |
| Candidate byte evidence | All **40/40 prepared wheels admitted**, metadata closure valid. Original index SHA256 `6345a6e2cd3c181492311027fe1d1a01873ffe6e0cda3e2e29277ee982056876` and all **14 report hashes** rechecked unchanged. `.local/native-audit/wheel-compat-candidates-20261116-01.json`. This is byte/metadata admission, not installation or inference acceptance. |
| Final state | Frozen isolated doctor exits **0**, Ruff on `src tests scripts` passes; branch `codex/python-migration`, no commit/staging/reset or external cleanup. All **298 recorded reference identities/hashes** and default catalog digest remain unchanged. `.local/native-audit/wheel-compat-resume-20261116-01-final-state.json`. Executable SHA256 `68b052d91101074c6a2162a9905f3f91932f986a29e7eab37cabffc6ee8c90c6`. |

Failed candidates remain preserved: suite 01 recorded **336 passes / one failure**
in the crash fixture; suite 02 recorded **1,836 passes / eight failures / three
skips** with MemoryError and child delays; suite 03 recorded **5,452 passes / one
failure / seven skips** in data cleanup; suite 04 recorded **5,044 passes / one
failure / five skips** in bootstrap cleanup. Narrow failed cleanup runs and native
reproductions remain under `.local/`. The final five-file serial suite and all
source/frozen/build checks use the frozen final source and test versions.
The bundle audit already completed the exact Packaging license checks. A redundant
standalone license wrapper refused to overwrite that valid report with
FileExistsError; the original successful report remained preserved.

Changed runtime: `src/amika/setup/engine_bootstrap.py`, `src/amika/setup/engine_environment.py`, `src/amika/setup/engine_probe.py`, `src/amika/setup/engine_store.py`, `src/amika/setup/engine_verify.py`, `src/amika/setup/engine_wheels.py`. Changed tests: `tests/test_audio_capture_worker.py`, `tests/test_engine_bootstrap.py`, `tests/test_engine_environment.py`, `tests/test_engine_probe.py`, `tests/test_engine_transaction_retry.py`, `tests/test_engine_verify_data.py`, `tests/test_engine_wheels.py`.
Updated `docs/managed-environment-bootstrap.md` and this status; other task writes
are repository-local ignored evidence. Reference files remained read-only.

Overall migration remains **about 85% (81-89% rough range)**. Default managed
installation, service startup, real optional inference/GPU, physical parity and
clean Windows release acceptance remain unfinished. The version-2 catalog and
both bootstrap blockers are unchanged. The previous **13 changed / six missing**
reference paths were preserved as an unfinished gate rather than re-audited;
physical AEC remains preparation-only.

### Next concrete tasks

1. Complete CPython/BGE and portable ComfyUI/node artifact and terms catalogs,
   immutable model revision/files/grants and authored service/resource catalog
   representation before enabling a default managed installation.
2. Connect owned bootstrap receipts, resource/model admission and managed service
   startup to native installation/recovery/selection. Keep actual optional
   installation/inference/GPU and portable 7z acceptance separate from fixtures.
3. Complete avatar orphan recovery, uncertain photo reconciliation, default-avatar
   provenance, the 19-path reference drift review and physical parity; then accept
   clean Windows install/setup/start/upgrade/uninstall without system Python,
   Node.js or Electron.

Commands and limits: [offline environment bootstrap](docs/managed-environment-bootstrap.md).
`dist/Amika/Amika.exe` remains a prototype directory bundle.

## 2026-11-16: Witch-only character cleanup (verified prototype)

Witch is the sole character target in Setup, Settings, normal startup and current
acceptance plans. Native defaults and the visible profile choice are Witch.
Original selections and resolved source descriptors must be named
`Witch.model3.json` (case-insensitive) or `魔女.model3.json`. Other character names
are rejected before native loading; a Witch-named link resolving to another
character is also rejected. Default folder/ZIP discovery filters to Witch, and
managed import/validation/paired saves enforce the same application policy.
Generic Cubism data parsers remain available for deterministic low-level fixtures.

Previous Standard renderer preferences remain readable in their original format.
Their Witch draft is visibly unsaved and cannot automatically resume until the
user saves it explicitly. Raw saved state, revisions, cancellation and exact
resource-cleanup ownership are preserved. No existing user state was inspected
or rewritten. Independent review found the stale-profile draft and redirected
descriptor cases; both are fixed with regressions and no open review findings.

Removed the actual repository-local IceGirl snapshot and owner record under
`.local/debug-ipc-icegirl/`, plus the full SDK source ZIP under
`.local/native-core-sdk/5-r.5/`. That ZIP contained eight upstream sample
characters: Wanko, Hiyori, Haru, Ren, Mark, Rice, Natori and Mao (164 embedded
sample files / 24,148,351 uncompressed bytes). Total removed from disk:
**34 files / 47,077,388 bytes**. Hash inventory and completed absence checks:
`.local/native-audit/witch-only-removal-20261116-01{,-completed}.json`.
All local Witch copies and the extracted model-free Core/Framework libraries,
headers, shaders and licenses remain. Historical reports/screenshots and
acquisition hash records remain evidence; current SDK retention claims were
updated. The read-only reference repositories were not modified.

### Verification

| Check | Observed result |
| --- | --- |
| Owning regressions | **296 distinct passing cases**: character policy 31, loading 27, file worker 86, paired selection 80, settings runtime 38, expression pipeline 34. The final expression file is clean, **34 passed**, XML suite time **31.58 s**. Reports: `.local/witch-policy-owning-03.xml`, `-04.xml`, `witch-policy-expression-final-06.xml`. |
| UI/CLI and native settings fixtures | **282 passed in 59.28 s**, no failures/errors/skips; `.local/witch-only-ui-20261116-02.xml`. Includes single-profile translations, explicit Standard-to-Witch save, early retired-character rejection, frame CLI and deterministic folder/ZIP setup. |
| Source/frozen settings | All **33 checks** pass and the JSON reports exactly match. The source report comes from the final native-settings test fixture; frozen CLI exit **0**. No real provider/device contact or native avatar rendering occurred. `.local/witch-only-frozen-settings-20261116-01/report.json`. |
| Final rebuild and bundle | Final build/check passed in **91.43 s**; **450 files**, all **209 included Amika modules** match current compiled source, **31 codec DLLs**, manifest and codec licenses match. `.local/witch-only-build-20261116-02.log`, `.local/native-audit/witch-only-final-01-bundle.json`. |
| Frozen admission and lint | Isolated Doctor exits **0**. IceGirl startup exits **2** before GUI/storage, with the selected data directory absent. Ruff on `src tests scripts` passes. `.local/native-audit/witch-only-doctor-20261116-01.json`, `witch-only-frozen-rejection-20261116-01.log`. |
| Final evidence | **578 distinct targeted passing cases** across 12 owning/UI files, with selected case/report hashes and current source/test/script/build inputs bound in `.local/native-audit/witch-only-final-01-state.json`. Executable SHA256 `635aaa7071c9954e095afa8beef3fad29124466c829e138d43330b20800b37b7`. Branch remains `codex/python-migration`; no staging/commit/reset. |

Earlier candidates are preserved. The first supplemental integration run recorded
241 passes and three failures from the changed chooser label and the native
settings fixture's old generic model name; both were corrected before the final
UI replay. One owning expression timeout fixture reported transient Windows
cleanup refusal during overlapping verification. The unchanged fixture passed
in isolation (7.37 s), and its entire 34-case file subsequently passed; core
cleanup policy was not changed. The final evidence selects the clean replay for
all expression cases. The initial build preceded three final runtime fixes; the
candidate compiled-code audit correctly refused those mismatches, and the final
rebuild/audit matches every module. This checkpoint runs targeted checks rather
than repeating the earlier full 8,533-case suite.

Changed runtime: `src/amika/avatar/character_policy.py`, `loading.py`,
`file_worker.py`, `selection_store.py`, `settings_runtime.py`, `src/amika/__main__.py`,
`src/amika/ui/avatar_settings_form.py`, `setup_window.py`, and
`src/amika/settings/probe.py`. Updated their owning fixtures, two Witch probe
scripts, product/readme/acceptance/native SDK docs and the asset manifest.

Witch licensing/provenance remains a release gate: `assets/manifest.json` still
has no bundled model, a null default avatar and release approval false. The
prototype requires explicitly selected Witch assets. No new physical rendering,
audio/GPU or clean-machine acceptance is claimed. Overall migration remains
roughly **85% (81-89% range)**; optional engine catalogs/install/startup, Witch
visual parity/provenance, physical checks and Windows release acceptance remain.

### Next concrete tasks

1. Complete Witch appearance, expression, motion and framing acceptance, verified
   asset provenance and redistribution approval before enabling a bundled Witch.
2. Continue approved CPython/BGE and portable ComfyUI catalogs and owned managed
   installation/service startup, then physical parity and clean Windows release
   acceptance. Existing orphan/PAP/reference-drift gates remain open.

For a fresh Witch-only manual setup, run
`.venv/Scripts/python.exe -m amika --data-dir .local/witch-only-manual-new` and
explicitly select Witch assets. Repeat the owning checks with a new repository
basetemp, for example
`.venv/Scripts/python.exe -m pytest tests/test_avatar_character_policy.py tests/test_native_renderer_cli.py tests/test_avatar_settings_form.py tests/test_setup_renderer.py -q --basetemp=.local/pytest-witch-only-manual-new`.

## 2026-11-26: bundled BGE source and ComfyUI node evidence

- Schema-4 catalogs can bind the bundled Amika BGE script and its MIT terms to
  fixed source IDs, destinations, sizes and SHA256 digests. The exact terms are
  read on the Setup worker and displayed in the review. Existing HTTPS-only
  plans keep their stored shape and digests. Bundled files are excluded from
  download totals. The installer handles byte publication and verifies bundled
  identities again during receipt admission. Recovery cannot publish blocked
  BGE or ComfyUI plans, including journals already on disk.
- Acquired the 38,557-byte ComfyUI-GGUF node ZIP at commit
  `373048b8403a7820620065210a691263d4da0a61`; its outer SHA256 matches the
  pinned catalog. All 16 members passed CRC checks and have recorded SHA256
  identities. The Apache-2.0 terms and `gguf>=0.13.0`, `sentencepiece`, and
  `protobuf` requirements are bound in
  `.local/catalog-preparation-20261126-01/comfyui-node-candidate.json` (SHA256
  `aab7502a0f8015cb50c45035fc15599f4d3ea832f0aca7469fcb84280262c8d2`).
- GitHub release metadata confirms the published size and advertised SHA256 of
  the 2,018,444,114-byte ComfyUI portable archive. The repository drive had about
  1.2 GB free before extraction or source proof, so its bytes and embedded
  inventory remain unverified. Fresh Hugging Face metadata confirms the
  BGE-M3 revision `5617a9f61b028005a4858fdac845db406aefb181`, the MIT model-card
  declaration and the 2,271,145,830-byte LFS weight identity. The snapshot has
  no LICENSE/NOTICE file. Model grant scope and actual weight bytes remain open.
  No optional engine, extension, or model was installed or executed.

### Verification

- The catalog, publication, download and storage batch passed **347 tests** with
  two privilege skips (`.local/bundled-bge-20261126-04.xml`). The native controls
  and probe batch passed **88 tests** (`.local/bundled-bge-qt-20261126-08.xml`).
  Both use deterministic fixtures. Earlier combined runs exposed test-only
  GUI-thread ownership errors. The final runs use the same worker boundary as
  production for the affected resource checks.
- The Windows development bundle rebuilt and passed the bundle audit. All **43
  engine checks** matched between source and frozen runs. The frozen process used
  a Windows-only PATH with Python environment variables removed. Reports are at
  `.local/bundled-bge-{source,frozen}-20261126/report.json`, both SHA256
  `9f9aab179e3472f9e16bfa14e0ae7dab3f4470b7021041b6f0f3145332abe832`.
  Executable SHA256 `5c49a2cef867316a2d03a3b2bdbecfb805f82e40fc88cbd34484156a649b5b1f`.
- Ruff passed on `src tests scripts`. Both optional bootstrap blockers remain
  active. This checkpoint estimates overall migration at **about 85% (81–89%
  range)**. No physical inference or clean Windows acceptance was performed.

To repeat the isolated source diagnostic from the repository root:

```powershell
.venv/Scripts/python.exe -m amika --engine-probe --data-dir .local/bge-probe-new --report .local/bge-probe-new/report.json
```

### Next concrete tasks

1. Bind BGE wheel terms to exact admitted members and resolve the model grant
   before publishing a default catalog. Connect owned environment receipts, model
   admission and service startup to Setup.
2. Acquire and inspect the pinned portable ComfyUI archive with enough free
   workspace space for the archive and proof trees. Record its CPython ABI and
   bundled distributions before resolving the node's pinned dependencies.
3. Complete Witch, physical device and clean Windows release acceptance.

## 2026-11-26: BGE CPU candidate and exact wheel license evidence

- Schema-4 wheel terms now bind a case-exact conventional license or notice
  filename inside the distribution's own pinned wheel. The terms URL identifies
  the exact wheel, and environment derivation checks the member size/hash after
  RECORD verification. Embedded CPython terms are checked against its source
  ZIP. Existing stored plan schemas and digests and the default v2 catalog are
  unchanged.
- Re-admitted all **40** Windows x64 CPU wheels and **102** exact wheel
  license/notice files. SentencePiece and Tokenizers have no matching embedded
  files and use four separately pinned source terms. Evidence lives at
  `.local/catalog-preparation-20261126-01/bge-wheel-terms.json`, SHA256
  `9d4587a1b20d14f892e32c25af31ae18e56a0034a45b2b51c66639b87bf0fd4d`.
- BAAI's license commit `053722828b8a25df8a825be6938d58ab19f2c2f7` adds
  `license: mit` while the advertised model-weight SHA256 and size stay fixed
  through the selected revision. The model author confirmed that BGE-M3 uses
  MIT. The exact model repository has no standalone model copyright notice.
  Evidence and source links are in [managed catalog contracts](docs/managed-catalog-contracts.md).
- The explicit CPU candidate in `.local/catalog-preparation-20261126-01/`
  (`bge-cpu-candidate.json`, SHA256
  `96fd37875af4aabcbbba582f299323e804643f0c91312dad7e58b698c9d95d6c`) passes
  schema and stored plan read-back, with **54 components** and **109 terms
  records**. The offline recipe derives **19,858 files / 630,178,742 bytes**,
  with **40 distributions** and six bound imports. The schema-2 request is
  **3,033,136 bytes** in the diagnostic paths. The selected PyTorch model weight
  remains an advertised LFS pin. This candidate does not enable setup or replace
  the default catalog.
- Environment materialization parses each pinned ZIP directory once per source
  while copying its files. Every write still has the same member size/hash check
  and ownership tracking. A regression counts archive reads during copying.
- On the Windows development host the real CPU candidate materialized all
  **19,858 files**, then the separate managed CPython **3.11.9 x64** completed all
  six exact import checks, re-inventory and owned-process cleanup. The native
  stage owner removed the stage. The run started with the per-file archive reader
  and took 1,189.86 seconds including cleanup. The grouped reader has deterministic
  fixture coverage. The bound runtime receipt is in
  `.local/bge-cpu-runtime-20261126-01/report.json`. No inference, provider call,
  model weight download, engine activation or clean-machine test occurred.

The focused catalog, wheel, environment and bootstrap suite passed **519 tests**
(`.local/wheel-terms-20261126-05.xml`). Ruff passed on `src tests scripts`. The
prototype rebuilt and passed the bundle audit. All **43** source and frozen
engine checks matched, with reports at `.local/wheel-terms-{source,frozen}-20261126/report.json`.
The packaged executable SHA256 is
`9a3c7c70f60de290246dbfdd9934b89a6128ae0beea3548cb708c169818fa09e`.

Repeat the owning checks from the repository root with a fresh base path:

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_engine_environment.py tests/test_engine_wheels.py tests/test_engine_contract.py tests/test_engine_catalog.py tests/test_engine_bootstrap.py -q --basetemp=.local/pytest-wheel-terms-new
```

Overall migration remains **about 85% (81–89% range)**. The next BGE milestone
is to bind the environment receipt and model admission to owned startup and wire
that path into Setup. Exact model-weight admission and distribution acceptance
remain separate. ComfyUI still needs enough repository-drive space for its
portable archive and proof trees.

## 2026-11-26: verified BGE startup prototype

- `src/amika/setup/engine_bge_launch.py` connects the interrupted interpreter
  receipt, model admission and service readiness work. The worker re-admits the
  environment against a verifier receipt issued in the same process, checks
  the registered service against the reviewed SHA256 and size, and pins the
  interpreter, script, model and generated manifest until the Windows Job stops.
  Cancellation and one deadline cover admission and readiness. Ambiguous
  cleanup retains the actual Job and input owners.
- `src/amika/setup/engine_probe.py` and the owning launch, service and probe
  tests cover copy-only and recreated receipts, changed environment, model and
  service bytes, cancellation and retained cleanup. A native Windows Job starts
  the actual standalone entry point with a fake encoder, reaches the exclusively
  bound loopback health endpoint, and releases the fixture file pins on exit.
- The refreshed [local CPU catalog](.local/bge-startup-catalog-20261126/report.json)
  pins the current bundled service. Its manifest and plan round-trip with the
  same **40 wheels**, **109 terms records** and **19,858 environment files** as
  the earlier candidate. The environment tree digest matches the previous run.
  The refreshed catalog SHA256 is
  `11f28d0f2da8560ba167bf98fd27d89d5ae61f331aa56603a28510b46effb992`.
  The older interpreter report remains evidence for its original candidate.

### Verification

- **634 targeted tests passed, 2 skipped** across the core and Qt batches.
  Reports are `.local/bge-startup-core-20261126.xml` and
  `.local/bge-startup-qt-20261126.xml`. The initial combined batch exited
  before writing a report. The two isolated runs provide the final results.
- Ruff, Windows prototype rebuild, bundle audit and isolated frozen Doctor
  passed. All **44** engine probe checks matched between source and frozen.
  Both reports have SHA256
  `0829ebe8fb2b120911ec549842e53f786ebc80cfa259f17ba1a20f31b6aafff86`.
  Executable SHA256
  `7430f2cbc435a7f4030c25f0698eca3ac652945a6b1a24384ce173a6b34213bc`.

From the repository root, repeat the [owning fixtures](docs/managed-environment-bootstrap.md)
or the source diagnostic with a fresh path:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
.venv/Scripts/python.exe -B -m amika --engine-probe --data-dir .local/bge-startup-probe-new --report .local/bge-startup-probe-new/report.json
```

### Next concrete tasks

1. Connect the startup worker to reviewed Setup installation and publish the
   selected installation only after model and runtime verification. Connect the
   long-lived process to Memory with identity independent of the assigned port.
2. Acquire the exact weights with adequate repository space and verify CPU
   inference. The pinned weights alone are 2.27 GB, and the repository drive
   had about 1.45 GB free. The refreshed catalog is for local verification and
   `MEMORY_BOOTSTRAP_UNAVAILABLE` is still active in the shipped catalog.
3. Continue ComfyUI archive admission, Witch provenance and visual acceptance,
   physical-device checks and clean Windows install-to-uninstall acceptance.

Overall migration remains **about 85% (81–89% range)**.

## 2026-11-26: D: storage, BGE Setup and Memory lifecycle

- Development storage for this run is isolated under `<local-staging>`.
  The BGE CPU snapshot contains the six exact catalog files, including the
  **2,271,145,830-byte** `pytorch_model.bin`. All sizes and SHA256 hashes matched
  the reviewed revision. The acquisition report is
  `<local-staging>/bge-cpu-20261126/model-acquisition.json`, SHA256
  `e942ad149c6c022669de5d0edb0f0bb0363b88ac426993a09b930f4c5d1f676b`.
- `src/amika/setup/engine_install.py` gates BGE selection on verified interpreter
  startup, model and script admission, child readiness, and complete owned
  shutdown. Recovery can finish from a complete local copy without downloading
  again. `start_bge_installation()` reopens an exactly selected plan on the
  worker after rebinding it to the trusted catalog supplied by its caller. The
  shipped catalog still reports `MEMORY_BOOTSTRAP_UNAVAILABLE`.
- `src/amika/setup/engine_bge_launch.py` transfers the temporary environment
  owner to the Windows Job. Its embedding fingerprint binds the device, model
  manifest, runtime tree, and service bytes across loopback port changes.
  `src/amika/memory/runtime.py` adds an injectable opt-in lifecycle owner that
  cancels pending startup and retires the Job after Memory operations drain.
  Production Memory routing and its connection ownership check are pending.
- The first real startup retries exited before readiness despite successful
  top-level imports. The direct XLM-R import traced the failure to TorchInductor
  falling back to `getpass.getuser()` in the stripped Windows environment.
  `engine_bootstrap.py`, `engine_verify.py`, and the standalone service now
  derive `TORCHINDUCTOR_CACHE_DIR` from each isolated cache root. The refreshed
  D: catalog retains the same model, 40 wheels, and environment tree. Its SHA256
  is `643e3bb574224d4634a49f5acb092e3636eb63f8eac3e8463651b25fcb2e8d0e`.
- The corrected manual run on D: verified all six imports in CPython 3.11.9,
  launched the real BGE service through its owned Windows Job, and verified
  the health identity and normalized **768-dimensional** document and query
  vectors. The two requests took **2.594 s** and **0.344 s**. The Job stopped
  and the 19,858-file runtime stage was removed. The snapshot and original
  source artifacts remain on D: for reuse. The report is
  `<local-staging>/bge-cpu-20261126/verification-fixed-01/report.json`, SHA256
  `ec43a08c79d7989fcb07d531d3e10334e181b9d6cf8baef16c92a9b8e835c748`.

### Verification

- **487 targeted tests passed** on D: across installer/Qt (107), Memory (69), and
  BGE startup/verifier/service (311). Reports are `setup-tests-install-06.xml`,
  `memory-tests-bge-regressions-20261126-02.xml`, and
  `startup-cache-tests-01.xml` under `<local-staging>`.
- Ruff, the D: Windows prototype rebuild, bundle audit and isolated frozen
  Doctor passed. All **44** engine checks matched between source and frozen.
  Report SHA256 `0829ebe8fb2b120911ec549842e53f786ebc80cfa259f17ba1a20f31b6aafff86`.
  Executable SHA256 `a5240d6f15d67a29e8b2521b1973cf2537e5e7c4ffc6e926debb951e9353e2f2`.
  The build is at `<local-staging>/prototype-20261126/cache-fixed-dist/Amika/Amika.exe`.

To repeat the launch, verifier and standalone service fixtures from the repo,
use a fresh test path on the selected drive:

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_engine_bge_launch.py tests/test_engine_bootstrap.py tests/test_memory_embedding_service.py -q -p no:cacheprovider --basetemp=<local-staging>/startup-tests-new
```

### Next concrete tasks

1. Admit the verified CPU candidate in a trusted Setup catalog after terms and
   install/upgrade acceptance. Connect the explicit managed Memory preference to
   that catalog and require connection ownership before sending Memory text.
2. Measure model startup and query latency against Memory's existing 300 ms
   deadline. Manual CPU verification used a longer diagnostic deadline and
   its query took 344 ms. GPU, physical-device, and clean-machine acceptance
   are pending.
3. Use the selected D: storage for ComfyUI portable archive admission and
   extraction. Continue Witch provenance and visual acceptance independently.

Overall migration remains **about 85% (81–89% range)**.

## 2026-11-26: managed Memory embedding connection

- `src/amika/memory/managed_embedding.py` checks the actual connected loopback
  socket against the live BGE root's retained Windows process handle before
  sending HTTP bytes. Connections are short lived and each new socket receives
  the same check. The adapter validates the health device and model revision,
  binds embeddings to the admitted revision, and preserves the stable provider
  fingerprint across port changes. A native fixture proved the owned process
  receives requests and an unrelated loopback listener receives zero bytes.
- `src/amika/memory/runtime.py` owns the managed adapter through Memory shutdown.
  `src/amika/memory/memory_manager.py` routes document jobs and queries through
  it when there is no configured manual provider. The existing native managed
  setting supplies the runtime factory only for an explicit opt-in. Its startup
  re-admits a selected plan against the trusted default catalog and requested
  device. The shipped catalog continues to block BGE activation.
- **349 targeted tests passed** on D:. Reports are `core-final.xml`,
  `qt-final.xml` and `selected-provider-final.xml` under
  `<local-staging>/bge-connection-20261126`. Four earlier mixed Qt fixture
  failures were corrected by running installer operations on the worker, as
  Setup does. Ruff, the prototype build, bundle audit and frozen Doctor passed.
  All **64** source and frozen Engine and Memory probe checks matched.
  Executable SHA256 `e2dbe8ecd3f82a2f965e7196e42150fed618ea7c49687d21710165144396f37f`.
- The real CPU rerun on D: confirmed the adapter's native peer check, health
  identity, and 768-dimensional document embedding. All five managed query
  samples timed out at the existing **300 ms** budget. A separate request with
  a longer diagnostic deadline returned a normalized query vector. The owner
  stopped the Job and removed the 19,858-file runtime stage. Report
  `<local-staging>/bge-cpu-20261126/verification-owned-01/report.json`, SHA256
  `452c6f365966c9531fc6c0380bb07f11075829a25ae1476545bc470489da0598`.

Run the connection test from the repository root with a fresh D: test path:

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_memory_embedding_service.py -k native_job_starts_standalone -q -p no:cacheprovider --basetemp=<local-staging>/bge-peer-test-new
```

Next, resolve CPU query latency and run the reviewed install, reopen and
upgrade flow before enabling the CPU candidate in the shipped catalog.

## 2026-11-27: BGE CPU query latency and upgrade recovery

- `src/amika/setup/engine_bge_launch.py` budgets up to four Torch intra-op
  threads for the managed CPU process, at most half the host's logical CPUs
  when fewer than eight are visible. The verifier, standalone service defaults,
  CUDA launch, and shared 300 ms embedding deadline stay at their prior settings.
  The same pinned CPU checkpoint produced equivalent vectors throughout the
  thread sweep. Across two runs, the median dropped from **320–326 ms** with one
  thread to **153–197 ms** with four. The slowest four-thread sample was **233 ms**.
- The real four-thread managed service on D: answered **10/10** direct queries
  within the deadline (**203–266 ms**). With a synthetic document indexed through
  Memory, **9/10** distinct queries completed the embedding path. One timed out
  and returned a keyword result. Full Memory recall took **290–389 ms**, including
  disk and ranking work. The timeout regression also verifies request cancellation,
  provider cleanup, and no query-cache publication on timeout. Both real runs
  removed their owned temporary environments. The reports are in
  `<local-staging>/bge-cpu-20261126/thread-sweep-01/report.json` and
  `<local-staging>/bge-cpu-20261126/managed-threads-01/report.json`.
- `src/amika/setup/engine_runtime.py` now lets a ready BGE plan open for review
  when the selected installation belongs to an older catalog. The fixture covers
  install, cancelled upgrade, preservation of the previous selection and files,
  recovery without re-downloading, and reopening the upgraded selection.
  Real install and upgrade acceptance remain open. D: had about **7.22 GB**
  free against the current reviewed install estimate of **8.48 GB**.
- **343 targeted tests passed** on D: (`core.xml` and `upgrade.xml` under
  `<local-staging>/bge-queries-20261126`). The rebuilt Windows prototype,
  bundle audit, Ruff, and isolated frozen Doctor passed. All **64** Engine and
  Memory checks matched between source and frozen reports. Prototype SHA256
  `00c89a6e1489c3481c99927986040017e5e5a17ffaa1fff54a7b9965555c312e`.

Repeat the focused checks with fresh D: fixture storage:

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_engine_bge_launch.py tests/test_memory_conversation.py tests/test_engine_install.py -q -p no:cacheprovider --basetemp=<local-staging>/bge-query-test-new
```

Next, complete the real reviewed BGE install, reopen and upgrade with enough
storage, then evaluate the CPU catalog for shipping. The overall migration
estimate remains about **85% (81–89% range)**.

## 2026-11-27: real BGE CPU Setup acceptance on D:

- Setup now detects native Windows x64 in `src/amika/setup/engine_hardware.py`
  through `IsWow64Process2`. The first review reported `WINDOWS_X64_REQUIRED`
  because the launch environment had neither processor variable that Python
  3.11's `platform.machine()` reads. The native probe passed on Windows build
  26300. Tests cover native x64, x86 on x64, and ARM64, including x64 emulation.
- The real BGE CPU candidate passed review, install, saved-selection reopen,
  upgrade review, upgrade install, and a second saved-selection reopen. Both
  reviews had 45 consent keys and required **8.48 GB**. D: had **16.64 GB**
  before seeding the cache, **14.17 GB** at first review, **11.33 GB** at
  upgrade review, and **8.81 GB** after the run.
- Install and upgrade took **469.08 s** and **474.98 s**. Reopen took
  **392.77 s** and **385.58 s** before serving normalized 768-dimensional
  embeddings in **250 ms** and **218 ms**. Both reopens used the same model
  revision and provider fingerprint. Both install trees remain. The final
  check found zero running child interpreters, zero temporary environment
  trees, and no pending BGE transaction.
- The diagnostic used exact pre-cached files and bypassed only
  `MEMORY_BOOTSTRAP_UNAVAILABLE` for the two reviewed component sets. The
  upgrade changed bundled service version metadata while reusing identical
  runtime, service and model bytes. Both reopens recreated the runtime from
  the saved selection in the diagnostic process. The run did not exercise a
  download through Setup, a full app restart, or the Windows installer.
  Report `<local-staging>/bge-real-01/report-native-arch.json`, SHA256
  `d9dee11655f764547d65569c8452a3fc3246536405b9fb79cb961e43c13ea6c9`.
- **92 targeted tests passed**, and Ruff, the Windows prototype build, bundle
  audit, and frozen Doctor passed. All **44** engine fixture checks matched
  between source and frozen. Evidence is under `<local-staging>/bge-real-01`.
  The prototype executable SHA256 is
  `a3a1493292c32869080d7c84136f744dd13eb4afe1f48944aa748ebb18a817f2`.

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_engine_hardware.py tests/test_engine_plan.py tests/test_engine_runtime.py -q -p no:cacheprovider --basetemp=<local-staging>/bge-setup-test-new
```

The BGE CPU catalog remains disabled by default. The next acceptance work is to
profile the repeated environment derivation and verification behind the six-minute
reopen, then verify the pinned catalog in Setup from an empty cache and a fresh
packaged app process. Binary upgrade and clean Windows release checks remain open.

## 2026-11-27: BGE CPU reopen profiling

- `src/amika/setup/engine_environment.py` now sizes hash reads to the expected
  file length and checks one byte past that length for EOF. This keeps the
  size, hash, cancellation and native file identity checks while reducing
  buffer allocation on small files. `tests/test_engine_environment.py` covers
  the bounded reads, short files, and trailing bytes.
- The same selected BGE CPU installation on D: reopened in **286.20 s** after
  the change, down from **385.42 s** (26%). Repeated parent inventory and hash
  scans fell from **24.55–27.53 s** to **3.44–3.67 s**. The first scan of the
  newly copied runtime still took **184.33 s**. Source recipe derivation took
  about **6 s** per pass. Both runs returned 768-dimensional normalized vectors
  with the same provider fingerprint and closed their owned service.
- **285 targeted tests passed** with Ruff clean. Profiles, logs and the JUnit
  report are under `<local-staging>/bge-reopen-20261127`. The standard
  prototype build, bundle audit, and frozen Doctor passed, and all **44**
  engine fixture checks matched between source and frozen. The executable is
  `<local-staging>/bge-reopen-20261127/prototype-final/dist/Amika/Amika.exe`,
  SHA256 `72a075d9a91f42e78d2cb0f6dbec6e62ba72d3d05bc7779ff35a6e426aff823a`.
- A frozen diagnostic build used Setup's native form and downloader to fill
  an empty D: cache with **52 pinned files (2,470,953,425 bytes)**. Windows
  then rejected a SentencePiece DLL at the path-length limit.
  `src/amika/setup/engine_install.py` now puts each temporary BGE runtime
  directly under its own UUID directory, shortening native file paths by
  **65 characters** while keeping installation receipts scoped by plan.
- The rebuilt diagnostic recovered the staged installation in **133.20 s**
  from the verified cache and passed Setup inspection. A separate frozen
  process reopened the saved selection in **117.36 s** and returned a
  normalized 768-dimensional vector in **203 ms**. It left no pending
  transaction, child interpreters, or temporary runtime directories. D: had
  **4.39 GB** free after this run.
- This was a diagnostic build with an override for the exact pinned CPU
  catalog. The recovery used files downloaded by the initial run. Reports
  `install-report.json`, `recover-fixed-report.json`, and `reopen-report.json`
  are under `<local-staging>/bge-reopen-20261127/packaged-acceptance`.
  The default catalog is still disabled. The uninterrupted empty-cache
  retest requires **8.48 GB** free. D: had about **4.06 GB** free after the
  standard prototype rebuild, and the command to reset the disposable
  diagnostic store was rejected by execution policy. The existing test
  installation, cache, and reports remain available for inspection.
  Binary upgrade and clean Windows release acceptance remain pending.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_engine_environment.py tests/test_engine_bootstrap.py tests/test_engine_bge_launch.py tests/test_engine_install.py tests/test_engine_verify.py -q -p no:cacheprovider --basetemp=<local-staging>/bge-reopen-test-new
```

## 2026-11-27: managed BGE download deadlines

- The first fresh-cache packaged retest reached the 30-minute Setup limit
  while transferring the 2,271,145,830-byte BGE weight. The 338,690,048-byte
  partial still matches its SHA256 ledger. A separate pinned-source range
  sample returned HTTP 206 at about 133 kB/s. Original evidence is at
  `<local-staging>/bge-retest-20261127/packaged-acceptance`.
- `src/amika/setup/engine_runtime.py` now adds a bounded transfer allowance to
  the default install deadline, based on bytes in the reviewed plan.
  `src/amika/setup/engine_download.py` uses the same 64 KiB/s estimate for
  large artifacts, with a two-hour minimum and 24-hour limit per artifact.
  The install allowance adds at most 24 hours to the 30-minute base. The
  downloader still uses the existing HTTP timeouts, range/identity checks,
  and SHA256 verification. Review, inspection, and recovery still use the
  30-minute operation deadline. Explicit test deadlines still take precedence.
- **146 focused tests passed** and Ruff passed. Tests cover the old time limit,
  late-result fencing, preservation of partial bytes, and explicit deadline
  overrides.
- A frozen diagnostic used a local HTTPX test transport to replay all **52**
  pinned public artifacts (**2,470,953,425 bytes**) into a fresh store. Setup
  reviewed 45 license keys, installed in **224.31 s**, and passed inspection.
  A separate frozen process reopened the same selection in **283.20 s** and
  returned a normalized 768-dimensional embedding. The child interpreter,
  pending transaction, and install lock were gone afterwards. The verifier
  request and startup model manifest remain in each owned work directory.
  Reports are at `<local-staging>/bge-transport-20261127`.
- The post-fix frozen diagnostic also started a fresh public HTTPS download at
  `<local-staging>/bge-budget-20261127`. Its command starts the separate reopen
  after Setup installation succeeds. Logs are under
  `.local/bge-download-budget-20261127`. Public installation and reopen remain
  pending, and the default BGE catalog remains disabled.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_engine_download.py tests/test_engine_runtime.py tests/test_engine_install.py tests/test_engine_settings_form.py tests/test_engine_settings_window.py tests/test_engine_transaction_retry.py -q -p no:cacheprovider --basetemp=.local/pytest-bge-download-budget-new
.venv/Scripts/python.exe -B -m ruff check --no-cache src tests scripts
```

## 2026-11-27: portable ComfyUI archive inventory

- Acquired the pinned **7-Zip 26.06** extractor and **2,018,444,114-byte**
  ComfyUI v0.42.1 portable archive in `<local-staging>/comfy-portable-20261127`.
  Both sizes and SHA256 digests match `assets/managed-engines.json`.
- `scripts/inspect_comfyui_portable.py` verifies both catalog pins before
  opening the archive. It lists members with the owned 7-Zip process, rejects
  unsafe member paths, and extracts only explicitly selected metadata and source
  files. It records the embedded interpreter's exact PE version, x64 architecture,
  ABI, and SHA256, along with package requirements, wheel tags, and file hashes.
- **52 focused tests and Ruff passed.** The actual pinned extractor passed a
  small fixture archive inspection, including exact CPython 3.11.15 identification,
  selected package metadata, and rejection under the real portable archive pin.
  ComfyUI, its embedded interpreter, and the GGUF node were not executed.
- Static inspection of the real archive passed. It listed **61,957 files**
  totaling **4,444,541,117 expanded bytes** and identified **CPython 3.13.14
  x64 (`cp313`)**. All **86** bundled distributions had `RECORD` metadata.
  Of the GGUF node's three direct dependencies, the archive contains
  SentencePiece 0.2.2. The remaining two are `gguf` and `protobuf`. The report
  is `.local/comfy-audit-live-20261127/report.json`, SHA256
  `b9773b3df2d56043d6272725d45e5e0efda57219d07b57656ffde46a770f5fc5`.
- Next, add support for the separate `cp313` optional-engine target in the
  contract and wheel checks, pin the missing wheels against the bundled
  versions, and verify owned offline ComfyUI startup. Managed ComfyUI and BGE
  remain gated. The overall migration estimate is **about 85% (81–89%)**.

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_comfyui_portable_inspection.py tests/test_engine_archive.py tests/test_engine_plan.py -q -p no:cacheprovider --basetemp=.local/pytest-comfyui-portable-new
.venv/Scripts/python.exe -B scripts/inspect_comfyui_portable.py --archive <local-staging>/comfy-portable-20261127/ComfyUI_windows_portable_nvidia.7z --extractor <local-staging>/comfy-portable-20261127/7zr.exe --work-dir .local/comfy-audit-new
```

## 2026-11-27: BGE public transfer recovery

- The public BGE Setup run passed its former 30-minute limit. At 2,766.8 s,
  the server closed the connection before delivering the complete model.
  All 51 smaller pinned downloads were complete. The 316,669,952-byte model
  prefix matched its saved SHA256 ledger and carried a strong ETag.
- `src/amika/setup/engine_download.py` reconnects on transient transport errors
  up to 12 times within the original deadline. Each retry re-admits the durable
  prefix, sends `Range` and `If-Range` as applicable, and verifies the full hash
  before publication. Cancellation, changed identities and invalid responses
  still stop the operation. A short body and a shared deadline have regression
  coverage. **115 focused tests passed**, and Ruff passed.
- The rebuilt frozen Setup diagnostic reviewed the same selection and resumed
  the real download past the previous failure point. Logs are under
  `.local/bge-download-budget-20261127` in `retry-build.log` and `retry.log`.
  The public transfer, Setup inspection and packaged reopen subsequently passed.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_engine_download.py tests/test_engine_install.py tests/test_engine_runtime.py tests/test_engine_transaction_retry.py -q -p no:cacheprovider --basetemp=.local/pytest-bge-network-retry-new
```

## 2026-11-27: public BGE CPU install and packaged reopen passed

- The fresh D: store completed the public transfer across two attempts. The
  frozen Setup diagnostic used the pinned CPU catalog override and the real
  HTTPS downloader. The retry installed **52 pinned artifacts (2,470,953,425
  bytes)** and passed Setup inspection. It took **4,586.48 s** from Install to
  confirmation, including the remaining download and the first runtime check.
- A different frozen process opened the same saved selection in **114.69 s**
  and returned a normalized **768-dimensional** document embedding in **234 ms**.
  Both reports passed. After exit there were zero owned interpreters or temporary
  environments, no pending BGE transaction and no install lock. The existing
  verifier request and model manifests remain available as diagnostic evidence.
- Evidence on `<local-staging>/bge-budget-20261127`: `retry-report.json` SHA256
  `296c6cb356373bee7fed72ad7cc2c0a7cb1293c6579dfd0562a4603066a9b50d` and
  `reopen-report.json` SHA256
  `4f6449ea73f2e65a709a2b111c7cba4f031a476c3ef6cef79143dcc1855b729b`.
- The dedicated binary replacement check below used a copy of this saved store.

## 2026-11-27: packaged BGE binary replacement passed

- Copied **4,980,470,640 bytes** from the verified installation into
  `<local-staging>/bge-bin-20261127` and checked the copy against the source.
  Ran the older frozen diagnostic, then replaced the executable and
  `_internal/base_library.zip` in the same application directory. The resulting
  371-file bundle matched the newer build byte for byte.
- The two processes reopened the same saved selection in **157.23 s** and
  **156.72 s**. Both returned a normalized 768-dimensional document embedding
  in **328 ms** with the same model revision and provider fingerprint. All
  **177 durable files** in the copy retained their exact hashes. The source
  store was unchanged. No owned process, temporary environment, pending
  transaction, or install lock remained. Ruff passed on the diagnostic script.
- Report `.local/bge-binary-upgrade-20261127/upgrade-report.json`, SHA256
  `54ba523175e701e8a98c418487cd03c581ebbeffe14930fd2cdfa9f7e2298a58`.
  The before and after reopen reports are in the D: copy's parent directory.
  This check used diagnostic builds with the same pinned catalog on the
  development host. Windows installer upgrade and clean-machine acceptance
  remain open. The default BGE CPU catalog is still gated.
- Next, add the verified ComfyUI `cp313` target to optional-engine contract
  and wheel admission, pin the missing `gguf` and `protobuf` wheels, and
  verify owned offline startup. Overall migration is **about 85% (81–89%)**.

To repeat on the development host, use fresh destinations and allow enough
space for a full copy plus temporary runtime materialization:

```powershell
.venv/Scripts/python.exe -B .local/bge_binary_upgrade_20261127.py <local-staging>/bge-budget-20261127/data .local/bge-transport-20261127/dist/AmikaBgeAcceptance .local/bge-download-budget-20261127/dist/AmikaBgeAcceptance <local-staging>/bge-bin-new .local/bge-binary-upgrade-new
```

## 2026-11-27: ComfyUI CPython 3.13 admission and GGUF node pins

- `engine_contract.py` and `engine_wheels.py` admit a separate Windows x64
  CPython 3.13 optional target for ComfyUI. Interpreter version, ABI, DLL,
  embedded path configuration, wheel tags, and markers agree with the reviewed
  target. BGE continues to require CPython 3.11. A CPython 3.11-specific wheel
  fails admission for CPython 3.13, while compatible stable-ABI wheels pass.
- Verified `gguf` **0.19.0** and `protobuf` **7.36.2** against PyPI's pinned
  wheel SHA256 digests and each wheel's internal RECORD. The report includes
  exact license-member hashes. The node's **12-package closure** uses these
  two wheels and ten bundled distributions, including SentencePiece 0.2.2.
  The same closure passed for Windows 10 and 11 x64. Candidate report
  `.local/comfy-pins-20261127/report.json`, SHA256
  `6652d38985309c1bcc2142cfc42a600730eb2d5f11f9615c2b1771413e0566dc`.
- **533 focused tests passed**, and Ruff passed. The real portable runtime and
  node were not installed or launched. D: had **1,346,449,408 bytes free**.
  Initial owned extraction needs **4,578,758,845 bytes** including its reserve.
  Next, use sufficient isolated storage for owned extraction, complete the
  offline bootstrap, and verify loopback startup. The shipped ComfyUI catalog
  remains gated. Overall migration is **about 85% (81–89%)**.

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_engine_contract.py tests/test_engine_wheels.py tests/test_engine_manifest.py tests/test_engine_plan.py tests/test_engine_environment.py -q -p no:cacheprovider --basetemp=.local/pytest-comfy-cp313-new
.venv/Scripts/python.exe -B -m ruff check --no-cache src tests scripts
```

## 2026-11-27: ComfyUI owned offline CPU startup passed

- Verified the exact portable archive and extractor again. The existing owned
  Windows 7-Zip extraction path admitted **61,957 files**, **5,994 directories**,
  and **4,444,541,117 expanded bytes** into `<local-staging>/cu-offline-20261127`.
- The diagnostic admitted all **16** pinned GGUF node files and used the bundled
  pip with `--no-index`, `--no-deps`, and `--require-hashes` to install the two
  reviewed wheels into a separate directory in that stage. Embedded CPython
  **3.13.14** imported Torch **2.14.0+cu130**, GGUF **0.19.0**, protobuf **7.36.2**,
  and SentencePiece **0.2.2**. The source archives were read-only.
- ComfyUI **0.42.1** reached loopback readiness in **20.86 s** using CPU and
  `--offline`. Both HTTP connections were matched against the owned Windows
  process. `/system_stats` confirmed the embedded CPU runtime, and
  `/object_info/UnetLoaderGGUF` confirmed the whitelisted node registration.
  Owned shutdown left zero child processes, listeners, or generated output files.
  This diagnostic used the application's offline flag and isolated caches.
  Network isolation at the OS level, generation, and GPU acceptance remain open.
- Reports and logs are in `.local/comfy-offline-20261127`. `startup-report.json`
  SHA256 `c63aeefb84686f2152752f356ccda18b649a20caa20e5c19a1a69521bb02014f`.
  **120 focused tests passed**, and Ruff passed on the diagnostic.
- Next, connect the reviewed archive, pinned wheels, and owned launcher to
  native Setup and the managed PAP provider. Verify restart, cleanup, and
  receipt admission through that path before enabling the shipped catalog.
  Overall migration is **about 85% (81–89%)**.

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_engine_archive.py tests/test_engine_process.py tests/test_comfyui_portable_inspection.py -q -p no:cacheprovider --basetemp=.local/pytest-comfy-offline-new
.venv/Scripts/python.exe -B .local/comfy-offline-20261127/probe.py startup-repeat
```

## 2026-11-27: Managed ComfyUI Setup and PAP integration

- Native Setup admits supported schema-4 Windows x64 portable contracts. The
  installer verifies the receipt and reviewed wheel bytes, requires a successful
  owned CPU readiness check and shutdown before selecting the installation, and
  re-admits that receipt on reopen. Recovery reuses verified downloads. The
  managed PAP provider uses the existing ComfyUI workflow and matches every new
  HTTP connection to the owned Job's process. It retains uncertain cleanup and
  keeps runtime writes outside the admitted installation.
- **310 integration and regression tests passed** using the selected D: scratch
  path. The final receipt recovery adjustment passed **58 focused tests**.
  Ruff passed. The fixture exercises failed readiness, recovery without new
  downloads, receipt reopen and provider restart. The real pinned portable
  diagnostic stage separately passed two CPU starts and owned shutdowns with
  the new launcher and transport, followed by a CUDA session on the **RTX 5050
  Laptop GPU** that returned a validated **32 × 32 synthetic PNG**. No scoped
  process or listener remained afterwards.
- The real-run reports are under `<local-staging>/cu-offline-20261127`.
  `integration-report.json` SHA256
  `eddce92b8cc0524042f69ca8170f242446c08e85a5998605541421b152e00674`.
  `integration-gpu-report.json` SHA256
  `5cb3ac8553047c2c123a062deb6be53d1540c422d0d4259b26fcf7b7681268c9`.
- Next, complete the schema-4 release catalog and run real Setup installation
  and model generation through PAP. The legacy shipped catalog is still gated.
  Its full model install currently estimates **58.39 GB** of free space before
  adding the two wheel entries. D: had **22.83 GB** at the final check. The
  GPU diagnostic used a built-in graph and establishes no model acceptance.
  Overall migration is **about 85% (81–89%)**.

```powershell
$env:TEMP = '<local-staging>/cu-test-temp'
$env:TMP = $env:TEMP
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_engine_comfyui.py tests/test_engine_archive.py tests/test_engine_install.py tests/test_engine_runtime.py tests/test_engine_plan.py tests/test_pap_managed_providers.py tests/test_pap_runtime.py tests/test_memory_embedding_service.py -q -p no:cacheprovider --basetemp=<local-staging>/pytest-comfy-integration-new
.venv/Scripts/python.exe -B -m ruff check --no-cache src tests scripts
```

## 2026-11-27: staging the pinned ComfyUI model files

- Moved the catalog-matched diffusion GGUF from `<local-models-dir>` and the
  catalog-matched BF16 VAE from the existing `<local-comfyui>` tree into the
  diagnostic stage at `<local-staging>/cu-offline-20261127/models`. Both
  destination files matched the catalog sizes and SHA256 digests after the move.
- Started the **9,350,798,360-byte** public download for
  `models/text_encoders/qwen3vl_8b_int8_convrot.safetensors` in that stage.
  The user interrupted it. The **1,908,904,169-byte** partial file and its
  source sidecar were removed at the user's request. No transfer was active.
- The user identified the complete encoder at
  `<local-models-root>/qwen3vl_8b_int8_convrot.safetensors`. `Get-FileHash -Algorithm SHA256`
  and the file length both match the catalog pin. Copied and verified it in
  the stage, preserving the original at the root of D:.
- All three staged models passed size, SHA256 and header checks, and the
  reference PAP workflow mapped to the exact staged filenames. Ruff passed on
  `.local/comfy-integrated-smoke-20261127/model_probe.py`. The preflight report
  is `<local-staging>/cu-offline-20261127/pap-preflight-3941d172c06c-report.json`.
  The model-backed run is pending. Windows reported 97% commit usage with
  **945,254,400 bytes** of headroom and a fixed page file configuration when
  the preflight finished. Next, run the staged PAP smoke when the host has
  enough memory and verify the output image and owned shutdown.

```powershell
.venv/Scripts/python.exe -B .local/comfy-integrated-smoke-20261127/model_probe.py --output-dir .local/gguf-preflight-new
.venv/Scripts/python.exe -B .local/comfy-integrated-smoke-20261127/model_probe.py --output-dir .local/gguf-generation-new --generate
```

## 2026-11-27: model-backed PAP and schema-4 ComfyUI candidate

- The managed PAP diagnostic used the existing diffusion GGUF, VAE and ConvRot
  encoder on an **RTX 5050 Laptop GPU**. The workflow returned a **768 × 768
  RGBA PNG** in **175.08 s** at 12 steps. The saved image decoded successfully
  and matched SHA256
  `da94c6441e2cde7c71de41f5742df886189ddb91b73228f9d4505a31a4ca5f16`.
  The run confirmed owned shutdown and a subsequent process check found no
  scoped Python child. The image and report are under
  `<local-staging>/cu-offline-20261127/pap-model-f6d0a758f010*`.
- `assets/managed-comfyui-candidate.json` pins the three existing models, the
  portable ComfyUI archive, its extractor, the GGUF node, two overlay wheels
  and source terms. Its metadata closure covers 33 distributions for the
  declared PAP and bootstrap roots on Windows 10 and 11 x64. The portable
  archive hash binds the rest of its contents. Native Setup can review this
  explicit candidate with the existing manifest loader.
- An independent extraction and hash pass matched all **130** contract-bound
  portable members. The candidate uses the original 98-byte
  `python313._pth` from the archive. The earlier GPU stage had an extra
  diagnostic path entry. The exact node archive and its 16 file pins, both
  wheel descriptors and embedded terms, and all three local model hashes
  matched. Evidence is in
  `.local/comfy-candidate-byte-proof-final-20261127/report.json`. Candidate
  SHA256 is `67fe799f00eef9bf92caeacebb372288ed199881a2c94d11471cb5dea9623dfe`.
- The native review fixture passes with adequate disk evidence and returns
  `INSUFFICIENT_DISK` at 20 GB. The plan currently requires **58.40 GB** free
  and lists **17.27 GB** of artifacts. Setup can reuse same-hash blobs already
  in its managed cache. The three diagnostic models live outside that cache,
  and the current space check does not credit cached bytes.
- Next, implement explicit hash-verified local artifact admission and account for
  reuse in Setup's space budget. Then run a real Setup install and reopen with
  the candidate, and generate from the selected receipt through PAP. Release
  provenance is still open, including the Qwen Research License's
  non-commercial limit and the quantized derivative's terms and notices.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_engine_runtime.py -k review_comfyui_candidate -q -p no:cacheprovider --basetemp=.local/pytest-comfy-catalog-new
```

## 2026-11-27: explicit local ComfyUI model reuse

- Native Setup can add up to three existing ComfyUI model files for a supported
  schema-4 catalog. Review checks size and SHA256 on the worker. Installation
  rechecks the selected bytes before downloads, makes one managed copy per
  model, and omits their download-cache blobs. A resumed plan gets disk credit
  for complete managed copies only after verifying their hashes. Receipts and
  PAP startup verify the owned copies after the original paths are gone.
- Read-only verification matched the real Qwen diffusion GGUF, VAE and ConvRot
  encoder at the existing D: paths. The candidate's free-space estimate fell
  from **58.40 GB** to **27.90 GB**. Planned network transfer fell from
  **17.27 GB** to **2.02 GB**. The repository volume had about **5.18 GB** free
  at review, which blocked the full real Setup install. No model was downloaded.
- **262 focused tests passed**, including interruption after copying, retry
  under lower free space, reopen after source removal, and refusal after
  installed-model tampering. Ruff passed on source, tests, and scripts.
- Next, run the real candidate Setup install and reopen on a repository volume
  with sufficient space, then verify managed PAP generation from the selected
  receipt. The existing staged GPU generation evidence remains recorded above.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_engine_comfyui.py tests/test_engine_runtime.py tests/test_engine_settings_form.py -q -p no:cacheprovider --basetemp=.local/pytest-comfy-model-reuse-new
```

## 2026-11-27: native ComfyUI acceptance command

- `scripts/probe_comfyui_setup.py` provides a real Setup worker review, the
  native license and installation window, and separate-process receipt reopen.
  Reopen can run the pinned PAP workflow with a synthetic reference and report
  CUDA, output hash, and owned shutdown evidence. All diagnostic writes are
  scoped to the selected repository `.local` directory.
- The real native worker matched all three D: model files. The plan reported
  **27.90 GB** required, **2.02 GB** remaining downloads and **5.22 GB** free at
  review. `INSUFFICIENT_DISK` was the only blocker. No download, installation
  or PAP job was started in this diagnostic.
- **107 focused tests passed**, and Ruff passed. An offscreen check opened and
  closed the actual candidate Setup window, rejected an empty receipt, and
  exercised the pinned workflow and PAP result reporting with a fixture.
- The install, reopen and real PAP commands are in
  [native managed engines](docs/native-managed-engines.md#verify-the-comfyui-candidate-on-windows).
  The next acceptance run needs storage with enough space. D: had **35.32 GB**
  free, and a test root there requires an explicit exception to the repository's
  write scope.

## 2026-11-27: ComfyUI offline Setup preflight on D:

- The user approved `<local-staging>/comfyui-real-setup-20261127` as the
  isolated test root. The diagnostic seeded and verified all eight non-model
  artifacts from existing local sources, totaling **2,019,683,103 bytes**.
  Its transport rejects fallback downloads.
- Native Setup verified the three selected model files and returned **ready**
  with **33.30 GB** free against **27.90 GB** required. The exact terms and
  source paths for the 42 reviewed license entries are in `license-review.md`
  in that root. Installation is pending explicit acceptance of the displayed
  terms. No runtime was started for this preflight.

## 2026-11-27: reference PAP workflow tested with existing ComfyUI

- At the user's request, the run read `my waipu/workflows/selfie.api.json`
  directly and used the existing staged ComfyUI runtime, the pinned
  ComfyUI-GGUF node and the three local model files. The workflow hash and all
  three model hashes matched. The idle native Setup review was closed before
  this check. The D: Setup test root has no pending or selected installation.
- The RTX 5050 Laptop GPU produced a **768 × 768 RGBA PNG** in **140.03 s**
  at 12 steps. Independent image decoding and the output SHA256 passed.
  Owned shutdown succeeded and the scoped Python process count was zero.
  Results and runtime writes stayed in `.local/gguf-live-20261127`, totaling
  **83,797,152 bytes**. The reference workflow retained its exact hash.
- Evidence is in `pap-model-c5121654e865-report.json` and
  `pap-model-c5121654e865.png` in the run directory. This verifies real PAP
  generation through the existing runtime. Native Setup install and receipt
  reopen remain untested.

```powershell
.venv/Scripts/python.exe -B .local/comfy-integrated-smoke-20261127/model_probe.py --output-dir .local/gguf-live-new --generate --resolution 768 --steps 12 --cfg 3
```

## 2026-11-27: external ComfyUI PAP restart and cancellation

- PAP records a private, endpoint-bound identity before submitting a prompt.
  **Recover interrupted jobs** reads the saved prompt's history, or reads
  bounded history when the acknowledgment was lost. Recovery can adopt a
  previously published output or retrieve the matching image. Publication is
  idempotent by job. Explicit cancellation persists the discard intent and
  sends the owned prompt ID to the running-prompt interrupt endpoint.
- The first live restart exposed a stale PAP writer lock after abrupt process
  exit. PAP now verifies the dead process and exact lock file identity
  under pinned ancestry before reclaiming it. A second live run stopped the
  PAP submitter after it durably recorded the prompt ID and reopened the
  saved job against the still-running isolated ComfyUI. It published exactly
  one validated **256 × 256 PNG**, retained one quota charge on reopen, and
  confirmed owned shutdown. Evidence is in
  `.local/pap-recovery-live-retry-20261127/report.json`.
- A separate live run cancelled an acknowledged running prompt. It targeted
  that prompt ID, published zero PAP images, retained one quota charge and
  shut down the owned runtime. Evidence is in
  `.local/pap-cancel-live-20261127/report.json`. Both runs used the existing
  runtime and local models with the read-only reference workflow.
- **407 PAP tests passed**, including lost acknowledgements, changed endpoint,
  unrelated prompts, restart after local publication and live-writer exclusion.
  Ruff passed. Managed-service restart recovery and native Setup install
  acceptance remain open.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$papTests = @(Get-ChildItem -LiteralPath tests -Filter 'test_pap_*.py' -File | ForEach-Object FullName)
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=.local/pytest-pap-recovery-new $papTests
```

## 2026-11-27: managed ComfyUI PAP restart recovery

- PAP saves the managed run directory identity and exact process identity before
  prompt submission. Recovery waits for process exit, then adopts a verified
  PAP copy or checks the original run's standard SaveImage PNG and embedded
  workflow. It uses the same job ID and quota charge. Missing output after
  confirmed exit resolves as failed. Unknown process state, replaced
  directories and invalid output remain uncertain.
- Two live runs used the existing portable runtime, local models and read-only
  reference workflow. Abrupt exit after acknowledgment produced zero PAP images
  and a failed job. Abrupt exit after ComfyUI saved the PNG but before PAP
  downloaded it recovered exactly one **256 × 256 PNG**. The published bytes
  matched the original managed output. Each run retained one quota charge,
  stayed at one managed process launch, reopened its terminal state, and left
  zero scoped processes. Evidence is in
  `.local/pap-managed-restart-checked-20261127/report.json`.
- The first saved-image check found that ComfyUI adds cache metadata and casts
  numeric inputs before embedding the graph. The verifier now compares node
  classes and normalized executable inputs while preserving exact integer
  values, including large seeds. **511 tests passed** across PAP and the
  managed launcher. Ruff passed. Native Setup installation and receipt reopen
  acceptance remain open.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$papTests = @(Get-ChildItem -LiteralPath tests -Filter 'test_pap_*.py' -File | ForEach-Object FullName)
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=.local/pytest-pap-managed-restart-new $papTests tests/test_engine_process.py tests/test_engine_comfyui.py
```

## 2026-11-27: native PAP photo history and export

- The Photos / PAP window can reopen an earlier finished photo. Manual
  selection survives status polling, and late thumbnails and clipboard
  responses are ignored after selection changes. **Copy** uses the full
  decoded image. **Save As** exports the original authenticated bytes to an
  explicitly selected new filename. **Open folder** verifies the existing
  output directory on the worker before dispatching Explorer.
- Windows Save As uses an exclusive native file handle. The file remains
  marked for removal until its bytes flush, so an interrupted write clears
  the incomplete export. The focused fixture verifies retry, existing-name
  preservation, refusal of modified source images, and no work on the Qt
  thread.
- PAP now persists validated output, caption, emotion, ETA and cooldown before
  emitting ready. A native subprocess test exits after that event with provider
  release deliberately blocked. Reopen restores the authenticated image and
  one quota charge. Restored uncertain jobs with legacy or missing submission
  identity still block new jobs and allow clean application shutdown.
- **559 tests passed** across PAP, chat preferences and the managed ComfyUI
  launcher. Ruff passed.
- Gallery commands are in the native photo dialog. A dedicated tray action and
  native Setup acceptance remain open. The next low-storage milestone is
  recovery of incomplete Witch import directories after abrupt process exit.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$papTests = @(Get-ChildItem -LiteralPath tests -Filter 'test_pap_*.py' -File | ForEach-Object FullName)
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=.local/pytest-pap-gallery-new $papTests tests/test_chat_preferences.py tests/test_engine_process.py tests/test_engine_comfyui.py
```

## 2026-11-27: interrupted Witch import recovery

- Folder and ZIP imports register Windows DPAPI CurrentUser ownership before
  staging. Each directory and empty output is claimed by native identity before
  file content is written. Recovery runs on the Avatar settings worker through
  **Retry avatar recovery** in Setup and **Retry cleanup** in Settings → Avatar.
  Ordinary loads leave the import store alone.
- Recovery removes only a fully claimed, unfinished tree after confirming its
  owner's exit. Complete receipts preserve their imports across interruption on
  either side of the journal's completion record. Live owners, damaged or absent
  markers, unknown nodes and replacement identities are preserved. Imports
  abandoned before journaling remain in place.
- **423 tests passed, 2 skipped** in 99.55 seconds across the importer, snapshot
  recovery, Setup and Settings. Both skips require Windows symlink permission.
  Real Windows subprocesses exited during asset and receipt writes and before
  and after the completion record. Ruff passed. This checkpoint uses source
  fixtures and did not rebuild the frozen application.
- Overall migration remains **about 85% (81–89%)**. The next low-storage task is
  a native tray action for Photos / PAP. Managed ComfyUI Setup installation and
  reopen remain deferred. Witch provenance, physical-device checks and clean
  Windows release acceptance remain open.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_avatar_import_store.py tests/test_avatar_recovery.py tests/test_avatar_recovery_integration.py tests/test_avatar_snapshot.py tests/test_avatar_snapshot_wire.py tests/test_avatar_selection_store.py tests/test_avatar_settings_runtime.py tests/test_avatar_settings_form.py tests/test_settings_avatar.py tests/test_setup_avatar_settings.py tests/test_setup_renderer.py -q -p no:cacheprovider --basetemp=.local/pytest-witch-import-integration-new
```

## 2026-11-27: native Photos / PAP tray action

- Native chat opened from Setup or `--chat` registers an Amika icon when the
  notification area is available. The English/Indonesian Photos / PAP action
  shares the chat button's opt-in and settings cleanup gate. It opens or
  restores the existing photo dialog. Chat shutdown removes the tray icon.
- A source probe used Qt's Windows platform and obtained valid tray geometry
  from the shell. A programmatic menu action reused one dialog across two
  opens, and shutdown hid both surfaces and stopped the owned workers. The
  isolated data directory was never created. The frozen build was not tested.
- **482 tests passed** in 47.33 seconds across PAP, chat preferences, Setup and
  the launcher. Ruff passed. The typed-photo fixture timed out on the first
  focused run and passed on the instrumented retry and in the broader suite.
- Overall migration remains **about 85% (81–89%)**. Next, expose Settings,
  Vision monitor and Exit through the tray and verify owned shutdown from it.
  Managed ComfyUI Setup installation and reopen remain deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$papTests = @(Get-ChildItem -LiteralPath tests -Filter 'test_pap_*.py' -File | ForEach-Object FullName)
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=.local/pt-reg-new $papTests tests/test_chat_preferences.py tests/test_setup_gui.py tests/test_launcher.py
```

## 2026-11-27: native tray Settings, Vision monitor and Exit

- The native tray menu now exposes Settings, Vision monitor, Photos / PAP and
  Exit in English and Indonesian. The first three use the existing chat
  controls and honor their settings and opt-in gates. Settings and Photos
  restore their existing dialogs. Opening the monitor leaves capture idle.
- Exit closes the app's main window. A Setup fixture verified that the command
  closes both the wizard and its chat. A direct-chat subprocess verified that
  the real launcher exits and joins the owned worker after the menu action.
- A source probe on Qt's Windows platform obtained valid shell tray geometry,
  triggered all three window commands, and exited through the tray with owned
  shutdown confirmed. Frozen and clean-machine acceptance remain open.
- **548 regression tests passed** in 57.41 seconds across chat, PAP, Setup and
  Vision. The five final tray checks also passed, including cancellation of an
  explicitly started screen capture fixture on Exit. Ruff passed.
- Overall migration remains **about 85% (81–89%)**. The next desktop item is
  adding tray controls for the active Witch overlay. Managed ComfyUI Setup
  installation and reopen remain deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$papTests = @(Get-ChildItem -LiteralPath tests -Filter 'test_pap_*.py' -File | ForEach-Object FullName)
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp=.local/st-reg-new $papTests tests/test_chat_preferences.py tests/test_chat_gui.py tests/test_setup_gui.py tests/test_launcher.py tests/test_vision_monitor_gui.py tests/test_vision_monitor_presence.py tests/test_vision_session.py
```

## 2026-11-27: Witch overlay tray controls

- The Amika tray exposes **Show Witch** and **Click-through** for the current
  activated overlay, both from Setup's chat and from standalone avatar mode.
  It waits for the active renderer's acknowledgment before updating its checks.
  Hidden overlays pass pointer input through while they continue rendering.
  Showing the same overlay restores its click-through setting. A replacement
  renderer starts visible and draggable.
- The Windows source probe used the previously selected Witch fixture and the
  compatibility renderer. Five acknowledged states matched the native layered
  window's input flag. The PID and HWND stayed constant, frames advanced, and
  tray Exit confirmed owned cleanup. The new controls have not been exercised
  on a rebuilt frozen artifact or with a physical mouse drag.
- **353 regression tests passed** in 62.60 seconds on the final run, and Ruff
  passed. Earlier runs hit timing failures in the existing typed-photo and
  renderer-start fixtures. Both fixtures passed in the final run.
- Overall migration remains **about 85% (81–89%)**. The next desktop item is
  saving monitor-relative overlay bounds and restoring them at startup. Managed
  ComfyUI Setup installation and reopen remain deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_avatar_proxy.py tests/test_avatar_render_process.py tests/test_avatar_session.py tests/test_avatar_session_recovery.py tests/test_setup_gui.py tests/test_launcher.py tests/test_chat_preferences.py tests/test_pap_runtime.py tests/test_pap_chat.py -q -p no:cacheprovider --basetemp=.local/wt-verified-new
```

## 2026-11-27: monitor-relative Witch placement

- Setup and standalone avatar launches read placement before activating Witch.
  A completed drag saves logical bounds relative to the most-overlapped work
  area. The private `desktop/avatar-placement.json` records hashed monitor IDs and
  merges updates atomically on a background worker. Loading or repositioning a
  renderer programmatically leaves the saved preferences intact.
- A disconnected monitor falls back to the primary monitor's saved bounds or
  its bottom-right corner. Bounds fit the current work area, and the missing
  monitor's record remains available for a future startup. Malformed placement
  files are preserved. Fixtures cover negative origins, output reordering,
  fallback, and late notifications from retired renderers.
- The Windows source probe ran the real Witch model. With a seeded disconnected
  monitor record it opened at `[65, 80, 420, 620]`. A scripted Qt drag saved
  `[135, 108, 420, 620]` while the renderer held its cache pins. A separate
  process restored those exact bounds. Both launches confirmed owned shutdown.
  The initial data-root save was blocked by the renderer's directory pin. A
  Windows regression exercises replacement in the corrected desktop subfolder.
  Physical monitor changes, mixed DPI and the frozen build remain unverified.
- **371 regression tests passed** in 44.43 seconds with the corrected path.
  Ruff and the whitespace check passed.
- Overall migration remains **about 85% (81–89%)**. Next, add native shortcut
  fallbacks for the tray commands. Managed ComfyUI Setup installation and
  reopen remain deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_avatar_placement.py tests/test_avatar_proxy.py tests/test_avatar_render_process.py tests/test_avatar_session.py tests/test_avatar_session_recovery.py tests/test_setup_gui.py tests/test_native_renderer_cli.py tests/test_launcher.py tests/test_display_launcher.py -q -p no:cacheprovider --basetemp=.local/wp-final-new
```

## 2026-11-27: native Windows shortcut fallbacks

- Ported the reference's three built-in shortcuts in their original fallback
  order. Microphone mute cancels owned push-to-talk and hands-free work while
  preserving opt-ins. The edit shortcut toggles click-through on the visible
  Witch overlay. The visibility shortcut uses the active renderer's acknowledged
  state. The tray displays the assigned keys and provides the same commands.
- A Qt Windows probe reserved `Ctrl+Alt+E` separately, selected
  `Ctrl+Alt+Shift+E`, delivered a synthetic `WM_HOTKEY` through the real
  dispatcher and verified release of Amika's registration. The separately
  owned registration stayed active. Physical key input and the frozen build
  remain open. Earlier attempts exposed the actual `MSG` field and event type;
  both are covered by the final fixture.
- **232 regression tests passed** in 24.69 seconds. Ruff and the whitespace
  check passed.
- Next in the original desktop plan are custom shortcut overrides and the
  rest of edit-mode positioning and resizing. Managed ComfyUI Setup remains
  deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_desktop_shortcuts.py tests/test_desktop_power.py tests/test_chat_preferences.py tests/test_hearing_gui.py tests/test_voice_input_gui.py tests/test_setup_gui.py tests/test_launcher.py tests/test_native_renderer_cli.py -q -p no:cacheprovider --basetemp=.local/hk-verified-new
```

## 2026-11-27: custom Windows shortcut overrides

- Chat from Setup, direct chat, and standalone avatar mode accept the
  reference `shortcuts.json` fields from the selected data directory or
  `DESKTOP_SHORTCUTS_PATH`. The three reference environment overrides take
  precedence over valid file preferences. The worker reads the chosen file
  off the GUI thread. No file is created on first use. Explicit empty fallback
  lists are honored, duplicate combinations are skipped, and microphone mute
  leaves `Ctrl+Shift+M` unregistered.
- The Windows source probe occupied a preferred key from the environment and
  verified that the custom file fallback `Ctrl+Alt+Shift+F21` registered,
  dispatched a synthetic `WM_HOTKEY`, and was released on exit. The separate
  binding and selected file were preserved. Physical key input and the frozen
  build remain separate checks.
- **236 regression tests passed** in 31.93 seconds. Ruff and the whitespace
  check passed.
- Next in the original desktop plan is full edit-mode positioning and resizing.
  Managed ComfyUI Setup remains deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_desktop_shortcuts.py tests/test_desktop_power.py tests/test_chat_preferences.py tests/test_hearing_gui.py tests/test_voice_input_gui.py tests/test_setup_gui.py tests/test_launcher.py tests/test_native_renderer_cli.py -q -p no:cacheprovider --basetemp=.local/hk-custom-new
```

## 2026-11-27: Witch overlay edit mode

- The tray and the original edit shortcut now toggle a separate edit mode.
  It enables the move grip and eight resize handles, temporarily overrides
  click-through, and restores the previous setting on exit. Both renderer
  backends share the same pointer editor. Resize uses the reference Witch
  portrait ratio. Existing saved sizes remain usable until resized. Completed
  edits and the reset command save through the current per-monitor store.
- The Windows source probe ran the real Witch model with the compatibility
  renderer. Scripted Qt gestures moved it from `[750, 206, 420, 620]` to
  `[720, 181, 420, 620]`, resized it to `[720, 181, 378, 576]`, and reset it to
  `[1484, 376, 420, 640]`. The probe verified the saved reset, restored native
  click-through, and confirmed the renderer PID and HWND stayed constant
  through exit. Physical pointer input, mixed DPI, and frozen-build checks
  remain open.
- **499 regression tests passed** in 51.30 seconds. Ruff and the whitespace
  check passed.
- Next in the original desktop plan is native overlay captions. Managed
  ComfyUI Setup remains deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_avatar_overlay_editor.py tests/test_avatar_overlay.py tests/test_avatar_proxy.py tests/test_avatar_render_process.py tests/test_avatar_display_protocol.py tests/test_avatar_display_check.py tests/test_setup_gui.py tests/test_avatar_session_recovery.py tests/test_avatar_placement.py tests/test_native_renderer_cli.py tests/test_launcher.py tests/test_desktop_shortcuts.py -q -p no:cacheprovider --basetemp=.local/witch-editor-new
```

## 2026-11-27: native Witch overlay captions

- Witch shows up to three lines of the current visible assistant reply,
  including text-only turns, plus brief microphone mute notices. The plain
  caption is mouse-transparent, follows the overlay size, and clears after
  6.5 seconds. Stopped or invalidated turns clear their caption, and an active
  reply stays bound to its original renderer. Rendering captions has no effect
  on speech acknowledgment or memory evidence.
- The renderer accepts bounded text and acknowledges each update. The proxy
  retains one in-flight update and coalesces any newer text to the latest value.
  Caption text stays out of renderer reports.
- A Windows source probe opened the existing real Witch model with the
  compatibility renderer. The caption accepted literal markup as plain text,
  rendered within the overlay, expired on its actual timer, and the owned
  renderer shut down cleanly. Frozen-build verification remains open.
- **372 regression tests passed** in 53.02 seconds. Ruff and the whitespace
  check passed.
- Next in the original desktop plan is optional Windows startup. Managed
  ComfyUI Setup remains deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_avatar_caption.py tests/test_chat_gui.py tests/test_chat_preferences.py tests/test_avatar_proxy.py tests/test_avatar_render_process.py tests/test_avatar_overlay_editor.py tests/test_speech_playback.py tests/test_voice_chat_gui.py tests/test_avatar_playback_relay.py tests/test_setup_gui.py -q -p no:cacheprovider --basetemp=.local/witch-caption-new
```

## 2026-11-27: optional Start with Windows

- Chat opened from the normal packaged launcher has a bilingual tray toggle.
  It starts off and reads the current-user Windows Run entry on a worker when
  the menu opens. The entry points to the quoted Amika executable and uses the
  default app data. Source, isolated-data and diagnostic
  launches omit the toggle. Windows Startup settings can independently disable
  the registered item.
- A confirmed toggle can add or remove the matching command. Foreign or malformed
  values are preserved, and a failed update refreshes the checked state. The
  prototype installer asks its bundled executable to remove its own entry
  during uninstall.
- **213 regression tests passed** in 31.35 seconds. The Windows check used the
  native mutex and command-line parser with a registry fixture. Ruff and the
  whitespace check passed.
- A fresh PyInstaller directory bundle passed the bundle audit and the isolated
  Setup launch and shutdown smoke test. The executable also rejected uninstall
  cleanup combined with an explicit data directory. The Windows startup
  registry was untouched during checks. Real sign-in and installer uninstall
  remain open. ISCC was unavailable.
- Next, complete the normal **Start Amika / Mulai Amika** path so returning
  users can start chat and Witch together from validated saved settings.
  Managed ComfyUI Setup remains deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_windows_startup.py tests/test_launcher.py tests/test_setup_gui.py tests/test_chat_preferences.py tests/test_chat_gui.py tests/test_desktop_shortcuts.py tests/test_desktop_power.py tests/test_native_renderer_cli.py tests/test_display_launcher.py -q -p no:cacheprovider --basetemp=.local/startup-regression
```

## 2026-11-27: Start Amika and Setup page layout

- **Start Amika / Mulai Amika** checks the saved Chat configuration and
  credential binding locally, validates the saved Witch selection, and opens
  chat after the renderer activates. Errors keep Setup visible with a retry
  button. A successful start records its checkpoint against the settings and
  avatar revisions without rewriting the settings document. Closing chat or
  using tray Exit stops the owned companion and renderer.
- Setup now builds only its hosted forms. The standalone provider editor was
  created as an unmanaged wizard child and painted over the active page. A
  Windows capture of the corrected summary is in
  .local/setup-final-page.png. The standalone editor is available in Settings.
- The renderer permits atomic child-file updates in cache ancestors on Windows
  while retaining directory move protection and sealed snapshot pins.
- **629 regression tests passed** in 90.48 seconds. Ruff and the whitespace
  check passed. A Windows source probe used an isolated copy of real Witch
  assets with local references, confirmed visible chat and Witch, saved the
  checkpoint while Witch was rendering and exited through the tray.
- A fresh PyInstaller bundle passed its audit. Windows UI Automation exercised
  the actual **Mulai Amika** button on first start and reopen. Both runs showed
  chat and Witch, hid Setup, and confirmed that the owned renderer stopped
  when chat closed. The packaged app was launched with Windows-only PATH and
  isolated data. No configured provider was contacted.
- Next in the original plan is physical Windows audio acceptance, starting
  with microphone intelligibility and speaker echo rejection. Clean-machine
  installer acceptance remains open. Managed ComfyUI Setup remains deferred.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.venv/Scripts/python.exe -B -m pytest tests/test_setup_gui.py tests/test_setup_avatar_settings.py tests/test_settings_wizard.py tests/test_settings_form_widgets.py tests/test_settings_runtime.py tests/test_settings_forms.py tests/test_settings_crash_recovery.py tests/test_settings_probe_cli.py tests/test_settings_probe.py tests/test_avatar_physics.py tests/test_avatar_snapshot.py tests/test_avatar_render_process.py tests/test_avatar_session.py tests/test_avatar_session_recovery.py tests/test_chat_preferences.py tests/test_chat_gui.py tests/test_windows_startup.py tests/test_launcher.py tests/test_native_renderer_cli.py tests/test_desktop_power.py -q -p no:cacheprovider --basetemp=.local/start-layout-final
```

## 2026-11-28: Windows microphone and echo test

- Source and frozen audio doctors configured Windows Voice Capture DMO in
  single-channel AEC mode. Both silent WASAPI probes confirmed 4,800 rendered
  frames including the final pause, zero endpoint padding and worker shutdown.
  **443 audio, chat and desktop power regression tests passed** in 36.88 seconds.
- Source and frozen preparation admitted the same locally synthesized speech
  fixture and matched its PCM hash. Both preparations left capture storage
  uncreated. An audible frozen Qt/DMO run then saved two 9.92-second WAVs in
  ignored local storage and confirmed capture-worker shutdown on both takes.
- Both recordings peaked at about 0.0011 normalized RMS across 512-sample
  packets and produced no voice-detector events in offline replay. The
  operator heard the speaker fixture and missed the speaking cue. A read-only
  Windows Core Audio check afterward also found the default microphone muted.
  The two recordings establish device I/O and cleanup. Echo rejection and
  microphone intelligibility remain unverified.
- Repeat the quiet and speaking takes after the operator unmutes the
  microphone. Then check live interruption and device switching. Reports
  are stored under .local/audio-acceptance-20261128 and the development
  bundle's isolated .local directory.

### Unmuted retest

- The frozen Qt/DMO probe completed both takes after the operator unmuted the
  microphone. The operator confirmed speaking during the first playback.
  The replay report classifies takes by the observed condition. Both capture
  workers shut down cleanly.
- Quiet playback produced zero voice starts or interruption events. Its peak
  512-sample RMS was 0.0082, below the 0.055 voice threshold. The speaking
  take peaked at 0.1872 and produced one start and one interruption trigger
  when replayed through the proactive gate. This establishes usable level
  separation for the tested speaker and microphone setup.
- The replay uses nominal sample timing and produced no complete speech
  segment before the recording ended. Live interruption with WASAPI,
  speech intelligibility, and device switching remain separate checks.

## 2026-11-28: Windows screen capture and exclusion

- The source Vision monitor captured a 240 by 120 physical-pixel region
  using the real Windows GDI worker. It observed the underlying owned window
  with exclusion enabled, and its own overlapping monitor when exclusion
  was disabled. A color change reached the in-memory fixture provider.
  Closing the last monitor cleared the context and released the capture
  thread and provider. The probe saved a metrics-only report at
  .local/vision-device-20261128/native-monitor.json.
- Witch's source and bundled display probes verified a 420 by 620
  framebuffer at device pixel ratio 1.0. With exclusion active, GDI returned
  all 260,400 background pixels. Affinity, geometry, and native shutdown were
  verified. The two direct PowerShell launches of the bundled diagnostic
  reported renderer exits before sampling. Two no-console launches with
  redirected output passed, including one from the repository working
  directory. The direct-shell failure remains unexplained.
- **953 regression tests passed** in 23.49 seconds. Source and bundled
  Vision monitor fixtures each passed 17 checks with all owners closed.
  The physical screen probe used only owned fixture windows. No screen
  images were saved, camera was opened, or configured provider contacted.
- Native inventory returned four camera entries. Next is capture and
  cleanup for an explicitly selected camera, then device-change behavior.
  Microphone follow-up is deferred at the user's request.

## 2026-11-28: Integrated Camera and device changes

- The selected Integrated Camera delivered a frame, stopped, and delivered
  another frame after reopening through the source native capture worker.
  Both captures released their workers and cleared their frame queues.
  The checks kept frames in memory and wrote a result-only local report.
- The webcam worker now observes Windows camera inventory changes and Qt
  active-device changes. It retires capture if the selected identity
  disappears or is replaced. Connecting another camera leaves a matching
  session active. Reopening the selected camera takes a fresh capture owner.
- **758 vision and desktop capture regression tests passed** in 13.84
  seconds. The final capture-worker run passed **49 tests**, including
  removal, explicit reopening, active-device replacement, and cleanup of
  the inventory watcher. Ruff and the whitespace check passed.
- The rebuilt bundle passed its audit and all **17** Vision fixture checks.
  Its real continuous camera test delivered one admitted frame to the
  loopback fixture before app shutdown timed out. A no-capture run shut
  down cleanly. The subsequent continuous and fresh-inspection tests
  timed out waiting for a frame. The packaged physical reliability and
  shutdown cause remain open.
- The shutdown investigation reproduced the hang in source after the
  capture worker had stopped and `main()` had returned. The native stack
  showed `QGuiApplication` waiting on its thread pool during teardown.
  Bypassing Qt's conversion of the Integrated Camera's CPU-backed NV12
  frames allowed the app to exit. Vision now uses the existing PyAV
  dependency for that conversion, including padded planes and color metadata.
- **759 vision and desktop capture regression tests passed** in 14.43
  seconds. The rebuilt bundle passed its audit. Source and rebuilt-bundle
  Vision fixture runs each passed **17/17** checks with all owners closed.
  Reports are under `.local/webcam-debug-20261128/vision-nv12-source` and
  `vision-nv12-frozen-final`.
- One source run and two runs of the rebuilt bundle each selected the real
  Integrated Camera in the Vision monitor, delivered an in-memory JPEG to
  the loopback fixture, and exited with code 0 after closing the monitor and
  chat. The source trace also confirmed camera, capture-thread, and Vision
  session shutdown. Reports are under `.local/webcam-debug-20261128` in
  `packaged-webcam-p0c0i51_`, `packaged-webcam-3jjopxky`, and
  `packaged-webcam-qs9zijzv`, respectively. An initial traced attempt
  failed before opening the camera (`packaged-webcam-mgtoia3j`).
- Physical USB hotplug was skipped at the user's request because no external
  webcam is available. Microphone follow-up remains deferred.

## 2026-11-28: Packaged physical screen capture

- Two runs of the rebuilt `Amika.exe` captured the exact 240 by 120 physical
  pixel region behind the overlapping Vision monitor at 96 DPI. Windows capture
  affinity and window overlap were verified. The local loopback fixture received
  both expected colors from the owned window. Reports contain only test results.
- Closing the last monitor stopped requests. Reopening it within the same chat
  resumed the selected region with a new frame. With Continuous turned off,
  **Inspect now** sent exactly one newly captured image and kept Continuous off.
  Both processes exited with code 0. An earlier harness run expected the reopened
  monitor to start idle. The corrected harness verifies the retained selection.
- **129 owning Vision tests passed** in 4.29 seconds. The physical reports are
  `.local/vision-device-20261128/packaged-screen-satt5r4q/report.json` and
  `.local/vision-device-20261128/packaged-screen-9p4hf9g6/report.json`.
- Windows listed the built-in and virtual cameras. Mixed-DPI and multiple-monitor
  acceptance remain open.

Rerun the packaged screen check from the repository root on this workstation:

```powershell
$env:QT_QPA_PLATFORM = 'windows'
.\.venv\Scripts\python.exe -B .local/vision-device-20261128/probe-packaged-screen.py .local/webcam-debug-20261128/bundle/dist/Amika/Amika.exe
```

## 2026-11-28: Packaged release preflight

- The current PyInstaller bundle passed its file audit. Its native
  `--settings-probe` passed **33/33** checks with isolated data and Windows-only
  PATH. It verified resumption at the earliest unfinished Setup step, optional
  skip and restart, DPAPI, and cleanup of all native windows and workers.
  The report is `.local/release-preflight-20261128/setup-fixture/report.json`.
- The packaged `--display-doctor` observed one display at DPR 1.0. See
  `.local/release-preflight-20261128/display.json`. Mixed-DPI acceptance
  requires a different display configuration.
- Next release check is compiling the prototype Inno Setup installer and
  testing install, upgrade and uninstall in a clean Windows environment.
  The Inno Setup compiler and Windows Sandbox were unavailable on this host.

## 2026-11-28: Prototype installer and lifecycle

- Verified the official Inno Setup 6.7.4 download against its published SHA-256
  and Authenticode signature, then set up the compiler in portable mode under
  `.local/installer-validation-20261128`. It compiled `packaging/amika.iss`
  using the existing audited bundle. The prototype installer is
  `.local/installer-validation-20261128/prototype/Amika Prototype Setup.exe`
  (83,746,370 bytes). The compile log is `compile-prototype.log` in the same
  validation directory.
- The isolated host lifecycle passed **22/22 checks**. A fixture install and
  a versioned 0.1.0 to 0.1.1 upgrade each matched all **450** bundle files and
  opened Setup with Windows-only PATH. Upgrade preserved settings and Setup
  progress byte for byte. Uninstall called the startup cleanup hook, removed
  the installed files and fixture shortcuts, and preserved application data.
- Fixture installers used a separate app ID, repository-local shortcuts and
  no Add or Remove Programs entry. The upgrade changed a fixture version file
  while exercising the same app bundle. The report is
  `.local/installer-validation-20261128/lifecycle-qgq9m6c5/report.json`.
  Rerun it with `.venv/Scripts/python.exe -B` and
  `.local/installer-validation-20261128/probe-installer-lifecycle.py`.
- **47 launcher, Setup and Windows startup tests passed** in 45.94 seconds.
  Next is the standard install, upgrade and uninstall on clean Windows.
  The release also needs the explicit user-data removal flow and approved
  Witch redistribution.

## 2026-11-28: Clean Windows upgrade preparation

- Built a 0.0.9 baseline installer from the earlier Companion Start bundle.
  The existing 0.1.0 installer carries the later bundle. Both bundles passed
  the file audit and their `--doctor` checks with Windows-only PATH. The
  installers share the standard prototype application ID and directory, and
  contain different `Amika.exe` binaries for the upgrade check.
- Both installers are in `.local/installer-validation-20261128/prototype`.
  The baseline compile log is `clean-windows/compile-baseline.log` under the
  same validation directory.

| Installer | Installer SHA-256 | Installed `Amika.exe` SHA-256 |
|---|---|---|
| `Amika Prototype Setup 0.0.9.exe` | `DEFA8F4AF4B6427A27F05E3BC726E9AFE4174501F9918EC85CC35C2D404D264D` | `AD4C57AD4E4E2E18F3429F2FD5002E2BD1F02BCCA340123F7A29B195ED7A0FC8` |
| `Amika Prototype Setup.exe` (0.1.0) | `CEB00388666A4B7B8CD2C5CCFB9A05281C8331B238AD38136535CEB479127A47` | `86CAF52E6A6B35C1E762A616114C735FB5D49096DC7572C74E0671024982427F` |

- Clean Windows execution is pending. Follow the steps in `docs/acceptance.md`
  when a clean guest is available.

## 2026-11-28: Standard installer on the development host

- The standard 0.0.9 and 0.1.0 installers passed **27/27 checks** on this Windows
  PC. Both installed at the default per-user path. The Installed Apps entry
  showed the expected version, and both Windows shortcuts targeted the
  installed `Amika.exe`.
- The baseline saved the language in the native Setup UI and advanced to
  Avatar. Upgrade replaced `Amika.exe` with the verified 0.1.0 binary and
  preserved settings and Setup progress byte for byte. The upgraded executable
  opened directly at Avatar and both launches exited with code 0. The probe
  resolved the desktop shortcut target and launched it with an explicit
  repository-local data directory.
- Uninstall invoked the startup cleanup hook and removed the temporary
  program directory, Windows shortcuts and Installed Apps entry. The isolated
  Settings and Setup files survived byte for byte. The report and installer
  logs are under `.local/installer-validation-20261128/standard-host-tuuaemu0`.
- The clean Windows release check and the explicit user-data removal option
  were pending at this host checkpoint.

## 2026-11-28: Optional prototype data removal

- The interactive uninstaller asks about data after the normal uninstall
  confirmation. **No** is the default. Silent uninstalls preserve data.
  **Yes** removes only the current Windows user's default
  `%LOCALAPPDATA%\AmikaPythonPrototype` folder. The frozen helper accepts no
  path argument. It rejects redirected root or ancestor directories and removes
  nested links by handle without entering their targets. The launcher marker
  prevents removal while Amika is running. A failure stops uninstall so the
  user can retry with any remaining data in place.
- **55 targeted tests passed** in 57.06 seconds. The final bundle passed its file
  audit and **33/33** Settings fixture checks. Its default-data startup smoke
  passed with isolated Local AppData, and its frozen removal command rejected an
  alternate data directory. Evidence is in `.local/uninstall-data-20261128`.
- The isolated Inno fixture passed **33/33 checks** for cancel, keep, remove,
  silent uninstall, and locked-file failure. It used the same dialog and
  command with a frozen helper pointed at disposable data. The adjacent
  `Amika` folder survived every case. Locked data kept the fixture installed
  for retry. The report is
  `.local/uninstall-data-20261128/uninstall-e2e-w33keug9/report.json`.
- Rerun the native fixture with `.venv/Scripts/python.exe -B` and
  `.local/uninstall-data-20261128/probe-uninstall-choices.py`.
- The current prototype installer is
  `.local/uninstall-data-20261128/prototype-final/Amika Prototype Setup.exe`.
  Its SHA-256 is `64A5B920AFAA6BB711969248A72B83FDDA630E9C32A80E7C79B1105EFDC3D7D4`.
  Its bundled `Amika.exe` SHA-256 is
  `1C93AB70AC8A7F4B0711969AF45990842B10C40F43ACD03196110BB094D5233E`.
- The clean Windows release check remains open.

## 2026-11-28: Updated standard installer on Windows 11

- The unmodified 0.0.9 baseline and current 0.1.0 installers passed **31/31**
  host lifecycle checks. Upgrade installed the current binary, preserved the
  repository-local data hashes and reopened at the saved Avatar step.
- A silent uninstall attempt with the upgraded Amika open stopped with the
  running-app message. The app, installed binary, registration and test data
  remained available. After Amika closed, silent uninstall removed the test
  program directory, both shortcuts and the Installed Apps entry while
  preserving the isolated data.
- The report and logs are under
  `.local/installer-validation-20261128/standard-host-9x_s4d2y`. Replay with
  `probe-standard-host-upgrade.py` in that validation directory, passing the
  Windows desktop and Start Menu Programs folders and the current installer
  from the previous section.
- No clean Windows guest was available. Clean release acceptance still needs
  the install, resume, upgrade and uninstall checks in `docs/acceptance.md`.

## 2026-11-29: Bundled third-party notices

- The prototype carries notices and metadata for **20 wheel distributions**.
  Verification matched **39 wheel notice files** byte for byte and checked
  the CPython, PyInstaller and PyOpenGL licenses under `_internal/notices`.
  The PyOpenGL notice came from the hash-verified 3.1.10 PyPI source archive.
- The bundle audit rejected the older incomplete bundle. A separate copy of the
  new metadata also failed after one license was removed. The rebuilt archive
  excludes the developer-only Pytest and Pygments modules that the previous
  build carried.
- The frozen bundle passed **88 fixture checks** across Settings, voice,
  Vision and Foto/PAP with isolated paths and Windows-only PATH. Reports and
  notice verification are under `.local/release-notices-20261129`.
- Rerun the audit with `.venv/Scripts/python.exe -B scripts/check_bundle.py`
  against `.local/release-notices-20261129/bundle/dist/Amika`.
- The current prototype installer is
  `.local/release-notices-20261129/prototype/Amika Prototype Setup.exe`
  (81,381,389 bytes), SHA-256
  `500BCC74DFED5814847E2E29DB615DCEDE9E502DDC4EC1CD4B553F12BD68461A`.
  The bundled `Amika.exe` SHA-256 is
  `E78E8DF0F44CE4609D235D63D41BBA8AD2C7C5406D0DC25CB9AD7446FBDB92DA`.
- Clean Windows acceptance and redistribution review remain open. The Qt
  wheels declare LGPL/GPL options and supply the commercial notice file.
  The release still needs the applicable Qt and codec texts and obligations,
  Cubism notices and Witch redistribution approval.

## 2026-11-29: Frozen codec redistribution audit

- Clean-Windows execution was skipped for this pass at the user's request.
  Clean-machine release acceptance remains open.
- Inspected both FFmpeg families in the current prototype. **12 FFmpeg DLLs**,
  both x264/x265 DLLs and the Qt media plug-in matched their installed wheel
  RECORD hashes. Isolated DLL loads verified the exact paths and codec lookup.
- PyAV's FFmpeg 8.0.1 loads both x264 and x265. The dependency release patch
  moved them from the GPL list to the version-3 list, accounting for the
  LGPLv3 license string. Qt's independent FFmpeg 9.0.1 reports LGPLv2.1+
  and exposes neither encoder. See [the codec audit](docs/release-codecs.md)
  and `.local/release-codecs-20261129/codec-report.json`.
- The existing bundle passed `scripts/check_bundle.py`. Next, validate a
  pinned PyAV build with both external encoders disabled, and match the Qt
  codec binaries to corresponding sources and notices.

## 2026-11-29: Saved native Vision controls

- The shared Setup and Settings Vision form now saves the default physical
  screen region, continuous-analysis interval and freshness, per-source change
  thresholds, screen JPEG width cap, and per-source JPEG quality. The native
  width remains capped at 1,280 pixels and the height at 720. Existing
  version-1 documents use the prior native defaults, including 80% quality.
- Chat retires the previous capture and provider owners before applying saved
  controls. Both continuous capture and fresh inspection use the saved encoding
  options. Opening a new monitor after applying settings leaves both sources off
  and camera discovery remains explicit.
- **869 tests passed** in 43.85 seconds across settings persistence, Setup,
  Chat settings propagation, Vision capture, and routing. Ruff passed. The
  source Vision probe passed **17/17** fixture checks and the source Settings
  probe passed **33/33**. Reports are in
  `.local/vision-controls-source-90d4de55/report.json` and
  `.local/settings-vision-controls-source-00d40e74/report.json`.
- Verify in Setup or **Settings → Vision** by saving a region and JPEG quality,
  reopening Settings, then opening the Vision monitor to confirm the saved
  region and both Continuous controls off. For automated replay, follow
  [the native Vision and Settings commands](docs/native-vision.md#verification-and-remaining-work).
- Next, persist an explicitly selected camera and resolve it during explicit
  discovery. This checkpoint covers source fixtures. Frozen and physical
  acceptance for the new controls remain open.

## 2026-11-29: Preferred camera persistence

- **Find cameras** in Setup and Settings lists camera metadata on the settings
  worker. Selecting a camera and saving writes its ID fingerprint in the existing
  version-1 Vision section. **No preferred camera** clears that preference.
- **Choose camera** in the Vision monitor matches the saved fingerprint against
  the current inventory. Duplicate display names remain distinct. When the
  saved camera is absent, the monitor waits for an explicit choice before enabling
  inspection or continuous capture. Opening the monitor performs no discovery or
  capture. Privacy settings still control monitor access.
- **91 focused tests passed** on the final camera changes. Ruff passed. The
  source Vision probe passed **17/17** and the source Settings probe passed
  **33/33** fixture checks. Reports are in `.local/vision-camera-pref-26889fb6`
  and `.local/settings-camera-pref-f5b8f82b`.
- A wider run reported **862 passed and one Setup startup timeout**. The timed
  standalone retry passed. Its trace showed the startup worker loading HTTPX's
  certificate bundle. The preferred-camera tests used synthetic inventories.
  Packaged and physical verification for the preference remains open.
- Next, prepare the release codec replacement described in
  [the codec audit](docs/release-codecs.md).

## 2026-11-29: Windows PyAV codec candidate

- Rebuilt PyAV 16.1.0 for CPython 3.11 x64 with stock FFmpeg 8.0.1 shared
  libraries. The seven FFmpeg DLLs report LGPL 2.1 or later. Live encoder
  lookup found no x264, x264rgb, or x265. The wheel also carries the exact
  MSYS2 winpthreads DLL and its matching notice. The repaired wheel SHA-256 is
  `8e5e422da1179b97adf7b2bd47b74bef0060b49aa7259ae676cec758bfc9d7be`.
- **145 focused tests passed** with the replacement wheel. MP3, WAV, and Opus
  PCM output and two NV12 camera RGB fixtures matched the development wheel
  byte for byte. Test media are synthetic and independent of the candidate's
  encoders. Reports are under `.local/codec-replacement-20261129`.
- `scripts/build_prototype.ps1 -CodecCandidate` produced a separate Windows
  directory bundle. The audit matched all bundled PyAV DLLs and extensions
  to the staged build and rejected the previous x264/x265 bundle in candidate
  mode. Frozen Voice and Vision each passed **17/17** checks with Windows-only
  PATH and isolated data. The bundle and reports are under
  `.local/codec-candidate-bundle`.
- Matched the Qt copy's exported FFmpeg configuration to the Qt 6.12.0
  Windows provisioning recipe for FFmpeg 9.0.1 and zlib 1.3.1. Next, finish
  the Qt and zlib notices and corresponding-source materials. Production
  installer and physical device acceptance remain open.
- Rebuild using [the pinned codec recipe](docs/release-codecs.md#windows-pyav-codec-candidate).

## 2026-12-07: Qt/FFmpeg/zlib notices and LGPL codec-candidate installer

- Added pinned verbatim notices under `packaging/notices/`:
  `Qt-6.12.0-LGPL-3.0-only.txt`, `Qt-6.12.0-GPL-3.0-only.txt` (`qt/qt5`
  commit `ef25002ed292b132d1ed3246bfcee1d24a9cd966`),
  `FFmpeg-9.0.1-COPYING.LGPLv2.1.txt`, `FFmpeg-9.0.1-LICENSE.md`
  (`FFmpeg/FFmpeg` tag `n9.0.1`, commit `bf1b838f2ab88b4f8fd83443325c782ea0e0f7fa`),
  `zlib-1.3.1-LICENSE.txt` (from SHA-1/SHA-256 verified `zlib-1.3.1.tar.gz` per
  Qt `coin/provisioning/common/windows/zlib.ps1`), and
  `CORRESPONDING_SOURCE.md` covering source URLs, commits, archive digests,
  configure flags, pinned DLL hashes, and dynamic-relinking paths for Qt 6.12.0,
  Qt FFmpeg 9.0.1, zlib 1.3.1, and the LGPL PyAV 16.1.0 / FFmpeg 8.0.1 candidate.
- Centralized `STATIC_NOTICE_FILES` and `QT_FFMPEG_DLL_SHA256` (all five
  `PySide6/*.dll` FFmpeg 9.0.1 binaries) in `scripts/check_bundle.py`, consumed
  directly by `packaging/amika.spec`, and updated `THIRD_PARTY_NOTICES.md` and
  `docs/release-codecs.md`.
- Added `-IsccPath` support to `scripts/build_prototype.ps1` and built both the
  LGPL codec-candidate directory bundle and prototype installer via
  `./scripts/build_prototype.ps1 -CodecCandidate .local/codec-replacement-20261129/candidate -Installer -IsccPath .local/installer-validation-20261128/compiler/ISCC.exe`.
  - Embedded `scripts/check_bundle.py --codec-candidate` passed; all 13 notice
    files are present under `_internal/notices/` (`CORRESPONDING_SOURCE.md`,
    `CPython`, `FFmpeg-PyAV` x4, `FFmpeg-Qt` x2, `PyInstaller`, `PyOpenGL`,
    `Qt` x2, `zlib`).
  - `.local/codec-candidate-bundle/dist/Amika/Amika.exe`: 9,687,833 B, SHA-256
    `155cc2ca22625511fb9134c0296669551f6a6dab6f05345cd6a0b3351554f637`.
  - `.local/codec-candidate-bundle/Amika Prototype Setup.exe`: 72,799,315 B,
    SHA-256 `696eaa3d5f69447e09874e932cacff5cd3d8337041e2600d724be407378ee988`.
- **Verification:** `pytest tests/test_bundle_notices.py tests/test_audio_decode.py tests/test_uninstall_data.py`
  (**47 passed**); `ruff check scripts/check_bundle.py tests/test_bundle_notices.py`
  passed.

## 2026-12-07: Tracked codec audit, ported diagnostics, release-gate packaging, and probe fix

- **Tracked live codec audit (`scripts/audit_codecs.py`, `tests/test_audit_codecs.py`, `docs/release-codecs.md`):**
  Replaced the untracked `.local` script with a tracked strict-LGPL DLL auditor
  supporting `--codec-candidate <dir>` (via `notices/BUILD.json`) and wheel
  `RECORD` mode, running PyAV and Qt Multimedia in isolated child processes with
  Windows-only `PATH`. Re-ran live on `.local/codec-candidate-bundle/dist/Amika/_internal`:
  `codec_audit_valid: true`, `strict_lgpl: true`, `failures: []` (PyAV 8.0.1
  `LGPL version 2.1 or later`, `avcodec-62-8273f2ab8d94099810d52b99382e50a0.dll`
  SHA-256 `386dd3a6d0b098dd429c984821569ceadbf1558db28914532e97430eb004d957`;
  Qt 9.0.1 `LGPL version 2.1 or later`, `PySide6/avcodec-63.dll` SHA-256
  `fd6b08a07310d34a6be4349172557f5a234bd66420e28934b625b669a763ba2f`; zero
  `libx264`/`libx264rgb`/`libx265` DLLs, imports, or encoders).
- **Ported Python diagnostics (`scripts/check_privacy.py`, `tests/test_check_privacy.py`, `src/amika/setup/doctor.py`, `tests/test_setup_doctor.py`, `src/amika/__main__.py`, `docs/parity.csv`):**
  - Ported `../my waipu/scripts/checkPrivacy.js` to `scripts/check_privacy.py`
    (counts-only output, committable-file git listing, doc placeholder redaction,
    UTF-8/UTF-16 decoding). Repo scan inspected 554 files (550 text, 4 binary;
    62 flagged, mostly historical docs/notices).
  - Ported `../my waipu/setup/doctor.js` to offline read-only
    `src/amika/setup/doctor.py` (`writes_performed: false`) with `--setup-doctor`
    and `--verify-hashes` launcher flags.
- **Release-gated packaging and uninstall (`scripts/check_bundle.py`, `tests/test_bundle_notices.py`, `packaging/amika.iss`, `scripts/build_prototype.ps1`, `src/amika/desktop/uninstall_data.py`, `src/amika/__main__.py`):**
  - Added `--release` gate in `scripts/check_bundle.py` requiring
    `--codec-candidate`, `assets/manifest.json` `releaseApproved: true`,
    non-empty `defaultAvatar`, and matching pinned asset SHA-256s (keeps
    `release_accepted: false`). Negative check on the current candidate bundle
    properly blocked on unapproved `assets/manifest.json`.
  - Added `#ifdef ReleaseBuild` to `packaging/amika.iss` (`Amika Setup.exe`,
    `%LOCALAPPDATA%\Amika`, `Local\Amika.Launcher`, `--remove-user-data`),
    parameterized `uninstall_data.py` with `prototype=True/False`, added
    `--remove-user-data` in `src/amika/__main__.py`, and wired `-Release` plus
    automatic `scripts/audit_codecs.py` into `scripts/build_prototype.ps1`.
- **Rebuilt candidate bundle and frozen verification:**
  - `./scripts/build_prototype.ps1 -CodecCandidate .local/codec-replacement-20261129/candidate -Installer -IsccPath .local/installer-validation-20261128/compiler/ISCC.exe`
    passed PyInstaller, `check_bundle.py`, live `audit_codecs.py`, and Inno Setup
    (including the `engine_probe.py` fix below):
    - `.local/codec-candidate-bundle/dist/Amika/Amika.exe`: 9,694,940 B, SHA-256
      `d57962a5a8e1d8cba65776d63ed8bb4b66a8b1a0fae01cc3ce0e044664fd0a37`
    - `.local/codec-candidate-bundle/Amika Prototype Setup.exe`: 72,803,553 B,
      SHA-256 `a4c0719505ede2e1fb08ffd1d155098606624afabdefd8ceb963e7de7f7a3ee6`
  - Frozen doctors on rebuilt `Amika.exe` (Windows-only `PATH`): **4/4 passed**
    (`--doctor`, `--audio-doctor`, `--display-doctor`, `--setup-doctor`).
  - Frozen fixture probes on rebuilt `Amika.exe` (Windows-only `PATH`,
    `.local/verify-20261207/`): **12/12 passed** (251/251 checks across
    `chat` 19/19, `voice` 17/17, `automation` 17/17, `input` 14/14, `hearing`
    17/17, `vision` 17/17, `chat-vision` 11/11, `vision-commentary` 21/21,
    `memory` 20/20, `pap` 21/21, `settings` 33/33, and `engine` 44/44).
- **Fixed `--engine-probe` interruption boundary (`src/amika/setup/engine_probe.py`):**
  Frozen `--engine-probe` initially failed at `stage = 'interruption'` (8/44)
  because `EngineDownloader.download` now retries transient `httpx.NetworkError`
  up to 12 times (`_MAX_TRANSFER_RETRIES`), causing single-fault injection to
  auto-resume instead of hitting the interruption boundary. Updated
  `engine_probe.py` to keep faulting `diffusion.safetensors` during
  `stage == 'interruption'` (after first chunk on `offset == 0`, before chunk
  on retries) and assert post-recovery resume requests in `stage == 'resume'`.
  - Rebuilt frozen `--engine-probe` (Windows-only `PATH`,
    `.local/verify-20261207/engine-probe-fixed/report.json`): **`valid: true`,
    44/44 checks passed**.
  - `pytest tests/test_engine_probe.py tests/test_engine_download.py tests/test_engine_install.py -q`:
    **64 passed** (36.67 s).
  - Focused new/edited suite (`test_bundle_notices.py`, `test_audit_codecs.py`,
    `test_check_privacy.py`, `test_setup_doctor.py`, `test_uninstall_data.py`,
    `test_launcher.py`): **30 passed** (13.64 s).
  - `ruff check src tests scripts packaging/entrypoint.py`: **All checks passed!**
  - Full `pytest -q --basetemp .local/pytest-20261207`: 16 pre-existing failures
    recorded in `.pytest_cache/v/cache/lastfailed` (none in newly added or
    modified modules; includes the previously noted Witch policy mismatch in
    `test_avatar_production_probe.py`).
  - Remaining non-code release gates (`assets/manifest.json` Witch approval and
    hashes, clean-Windows VM install/upgrade/uninstall, physical hardware /
    AEC / mixed-DPI / GPU checks, and BGE/ComfyUI real-engine acceptance)
    remain open.

## 2026-12-08: Green full test suite, privacy remediation, and Clean-Windows VM test kit

- **Full test suite green (`tests/test_avatar_production_probe.py`, `tests/test_engine_bootstrap.py`, `tests/test_engine_store.py`, `tests/test_engine_bge_launch.py`):**
  - Updated `test_avatar_production_probe.py` CLI fixtures to `Witch.model3.json`
    for the Witch-only character policy.
  - Aligned ambient environment scrubbing in `test_engine_bootstrap.py` with
    `engine_verify._prepare_environment` (catching `*_KEY`, credential markers,
    and `PYTHON*` overrides) and routed `verify_environment` /
    `launch_verified_bge` / close calls in `test_engine_bootstrap.py` and
    `test_engine_bge_launch.py` onto a worker thread so they satisfy
    `engine_resources._worker_guard` when run after Qt tests in the same
    process.
  - Fixed `test_engine_store.py` proof-directory tamper injection to trigger on
    the first `scan_tree` call (`EngineArchiveExtractor._seven`) so
    `ArchiveOwnership.retry_cleanup` observes the injected byte.
  - Complete serial suite across all **237 test files** (16 clean batches,
    `QT_QPA_PLATFORM=offscreen`): **8,837 passed, 7 skipped, 0 failed, 0 errors**.
  - `ruff check src tests scripts packaging/entrypoint.py`: **All checks passed!**
- **Privacy remediation and scanner calibration (`scripts/check_privacy.py`, `tests/test_check_privacy.py`, 7 docs):**
  - Redacted personal user-profile paths and local workstation drive paths from
    `docs/cubism-js-provenance.md`, `docs/migration-plan.md`,
    `docs/reference-native-contracts.md`, `docs/native-managed-engines.md`,
    `docs/openamika-renderer-reference.md`, `CONTEXT.md`, and `STATUS.md` while
    preserving all technical evidence and SHA-256 hashes.
  - Calibrated `scripts/check_privacy.py` for standard OS `C:\Windows`
    fallbacks, MSYS2 doc prefixes, upstream verbatim notices under
    `packaging/notices/`, and RFC 2606 / synthetic fixture markers in `tests/`,
    while keeping `machineIdentity`, `apiKey`, and `credentialLiteral` enforced
    across all files.
  - `.venv/Scripts/python.exe scripts/check_privacy.py`: exit **0**,
    **554 files (550 text, 4 binary), `failing_files: 0`**.
- **Packaged LGPL Vision verification & Clean-Windows VM test kit (`packaging/amika.iss`, `docs/acceptance.md`):**
  - Parameterized `AppVersion` in `packaging/amika.iss` (`#ifndef AppVersion`,
    default `0.1.0`) for reproducible `0.0.9 -> 0.1.0` upgrade builds.
  - Frozen LGPL `Amika.exe --vision-probe` (Windows-only `PATH`,
    `.local/verify-20261208/vision-probe/report.json`): **`valid: true` (17/17)**;
    `--setup-doctor`: **`ok: true`**, `offline: true`, `writes_performed: false`.
  - `scripts/check_bundle.py` (`prototype_bundle_valid: true`) and live
    `scripts/audit_codecs.py` (`codec_audit_valid: true`, `strict_lgpl: true`)
    passed on `.local/codec-candidate-bundle/dist/Amika`.
  - Compiled Clean-Windows VM test kit under `.local/vm-test-kit/`
    (`SHA256SUMS.txt`):
    - `Amika Prototype Setup 0.0.9.exe`: SHA-256
      `af5b351efcb37b2f44aae53b7fa91f22e4fe84b500274a0c8629998d334d9512`
    - `Amika Prototype Setup 0.1.0.exe`: SHA-256
      `a4c0719505ede2e1fb08ffd1d155098606624afabdefd8ceb963e7de7f7a3ee6`
    - `Amika.exe`: SHA-256
      `d57962a5a8e1d8cba65776d63ed8bb4b66a8b1a0fae01cc3ce0e044664fd0a37`
  - Updated `docs/acceptance.md` with the Clean-Windows VM runbook and exact
    hashes. `release_accepted: false` and `assets/manifest.json`
    `releaseApproved: false` remain truthfully unaccepted until the fresh
    Windows VM pass and Witch provenance/redistribution approval complete.

## 2026-12-08 — Witch setup for the Windows VM

- Prepared the private `.local/vm-test-kit/Witch-VM/` folder. The selected
  Witch metadata referenced 18 external expression files. The copy includes
  the matching expression files from the read-only reference and points to
  them inside its own folder. All 23 referenced assets passed validation.
  Paired setup save, reopen and managed import passed with isolated test data.
- Setup now compares folder and ZIP discovery results with the selected source
  as a filesystem path. The Windows regression reproduces the empty candidate
  list when the Qt picker supplies forward slashes and the worker returns backslashes.
  The focused setup, avatar settings and import pytest suites reported **279
  passed, 1 skipped**. Ruff passed for the two changed Python files.
- The existing VM kit build passed a frozen smoke check on the Windows host
  with `--avatar <portable model> --renderer legacy --smoke-test 1200`. It
  painted **53 frames** with **18 expressions** loaded and reported clean
  window, SDK, snapshot and worker shutdown.
  Evidence: `.local/witch-vm-frozen-gap9flxj/report.json`.
- Rebuilt the LGPL prototype with the discovery fix using a fresh PyInstaller
  build under `.local/vm-avatar-patch-0.1.1/` and compiled the prototype using
  `ISCC /DAppVersion=0.1.1`. The installer is
  `.local/vm-test-kit/Amika Prototype Setup 0.1.1.exe` (72,803,866 bytes,
  SHA-256 `561ac309db13a2fb3d6e47f3f3538ce3a5fc9724312f22f4af69f58e9ba1cf7c`).
- The rebuilt bundle passed `check_bundle.py --codec-candidate`, the live strict
  LGPL audit, all 14 setup tests, the frozen `--setup-doctor`, and all 33
  frozen `--settings-probe` checks. The executable contains the patched Setup
  event handler. Frozen reports are under `.local/vm-avatar-patch-0.1.1/verify/`.
- Next, install `0.1.1` in the guest and import the local copy of the portable
  folder via **Import folder**. Select its `.model3.json`, save the compatibility
  renderer selection, and run **Test avatar**. Guest install, import, and overlay
  verification are pending.

## Desktop branding — source integration

- Qt windows and the notification tray now reference the original Amika window and tray PNGs. PyInstaller and Inno Setup are configured to use the matching ICO; the Witch release manifest is unchanged.
- `src/amika/ui/icons/{icon.ico,icon.png,tray-icon.png}` match the three original desktop-companion assets byte for byte.
- The two icon checks failed before integration. After copying the originals, `pytest -q tests/test_launcher.py tests/test_bundle_notices.py` passed all 13 tests. The native source Setup smoke test (`--data-dir .local/icon-preview-b948 --smoke-test 1200`) opened the GUI and stopped its avatar workers. This is not a packaged-installer or VM test.


## Desktop branding — Windows prototype verification

- Built `dist/Amika/Amika.exe` and `Amika Prototype Setup.exe` in `.local/branding-vufdqy_p/` using the checked-in PyInstaller spec and Inno Setup prototype configuration (`AppVersion=0.1.1`).
- Both packaged PNGs and the default icon image in each executable matched the originals byte for byte (`icon-resources.json`). Windows `PrivateExtractIconsW` returned identical pixels from the ICO, app and installer at 16, 32 and 256 px.
- All 13 launcher and bundle tests passed. `scripts/check_bundle.py` and `scripts/audit_codecs.py` with the staged LGPL candidate reported no failures. Packaged Setup opened with isolated data and stopped its avatar workers (`setup-smoke.json`, `setup.png`).
- Preview without installing: `.local/branding-vufdqy_p/dist/Amika/Amika.exe --data-dir .local/branding-vufdqy_p/preview --smoke-test 5000`. The installer was not run; clean-Windows install, upgrade and uninstall testing remains deferred.

## 2026-12-09: Setup text contrast on Windows

- The 0.1.1 stylesheet failed the dark-palette warning regression at **1.07:1**. In the first 0.1.2 frozen build, Windows UI Automation advanced from Language to Avatar with isolated data, opened the missing-model warning and dismissed it with OK. The warning measured **15.93:1**; the wizard title still measured **1.24:1**. Screenshots and the exit-0 worker-shutdown report are in `.local/ui-contrast-0.1.2/warning-p3xyo_xa/`.
- Qt ModernStyle filled the page title with the dark system Base color. Wizard labels now let the parent surface show through. The rendered regression failed for the title before this change and passed afterward. `pytest -q tests/test_setup*.py tests/test_launcher.py tests/test_bundle_notices.py` with offscreen Qt and an isolated base directory: **107 passed**. Ruff passed for the changed theme and test.
- The native Windows source run showed the Language heading at **15.93:1** and stopped its avatar workers (exit 0; `.local/ui-contrast-0.1.2/source-V2c63M/`).
- Rebuilt `.local/ui-contrast-0.1.2-final-9gsxurie/Amika Prototype Setup.exe` (72,782,424 bytes; SHA-256 `0d3288effb804db2c9b4ba894dfe6ad1d5a019b32268ec183b7ef1c22818357d`). Both the bundle and strict LGPL codec audits passed with no failures.
- In the rebuilt Windows app, the Language and Avatar headings and the missing-model warning each measured **15.93:1**. Dismissing the warning returned to Avatar; the app exited 0 and stopped its avatar workers. Screenshots and smoke report: `.local/ui-contrast-0.1.2-final-9gsxurie/warning-ffp99lfg/`. Next: install, upgrade, and uninstall on a clean Windows VM; release acceptance remains open.

## 2026-12-09: Native main window with Witch and the chat sidebar

- Start Amika waits for a fresh, generation-bound alpha frame before opening
  the companion window. The selected Compatibility or Native Core worker
  publishes through two bounded shared-memory slots at up to 30 frames per
  second. The same worker moves Witch to the desktop through the tray and
  restores the saved overlay placement. The scene pauses frame transfers
  while hidden or minimized.
- The lavender sidebar has selectable chat bubbles, scroll-follow with a
  New messages action, an IME-aware composer, and a native Vision monitor
  shortcut. The composer and collapsible controls reuse existing services.
  Choose scene background imports a validated local JPEG with atomic replace
  and backup. Background and Witch assets are excluded from the installer.
- Windows source checks started both renderers with Witch on isolated profiles,
  completed a deterministic chat turn, imported the local shrine JPEG, and
  switched scene → desktop → scene with the same worker. The workspace
  framebuffer included transparent, opaque, and partial alpha. Both runs
  read back capture affinity `0x11` and confirmed native resource shutdown.
  The 1280×720 client at 100% and 150% Qt scaling kept the composer visible.
  Evidence: `.local/host-workspace-0.1.3/source-legacy-01/` and
  `.local/host-workspace-0.1.3/source-core-scaled-01/`.
- A controlled GDI crop on the Compatibility source workspace at 150%
  scaling found 256/256 pixels of the owned background window with
  exclusion active, and 0/256 when affinity was cleared. The check restored
  affinity and shut down its workers.
  Evidence: `.local/host-workspace-0.1.3/source-legacy-gdi-01/`.
- The focused offscreen UI and launch run passed 131 tests covering Setup,
  chat, preferences, voice, vision, scene import and capture affinity
  (`--basetemp=.local/pytest-workspace-final-ui`). The sidebar fixtures also
  covered Enter, Shift+Enter, IME commit, scroll position and light/dark
  palette contrast.
- The renderer, display protocol, and shared-frame regression suite passed
  221 tests. The proxy, loader, and session fixture runs passed 146 tests.
  Ruff passed for `src`, `tests`, `scripts`, and the packaging entry point.
- Built and audited `.local/vm-test-kit/Amika Prototype Setup 0.1.3.exe`
  (72,808,314 bytes, SHA-256
  `c225bbe7312408a727217597c06f73658763c4fc50046244a585e3e7e6bf5c68`).
  Both the bundle check and strict LGPL audit passed. All 234 packaged
  Amika modules matched source bytecode. The archive check found no private
  model or scene assets. Build records: `.local/companion-0.1.3-final-z9i_2562/`.
- On the Windows host, the frozen 0.1.3 app reopened the same disposable
  profile that started under 0.1.2. Compatibility drew a 690×1024 scene
  frame, capture affinity read back as `0x11`, and the app stopped its
  workers on exit. Settings, renderer selection, and setup checkpoint files
  matched their prelaunch hashes. Evidence:
  `.local/host-workspace-0.1.3/frozen-upgrade-01/`.
- VMware reported zero running guests and the Windows 11 guest requires
  manual unlock. Guest rendering and the in-place installer upgrade remain
  pending. Run the kit's `check-upgrade-0.1.3.ps1 -DisposableAccount` in
  a disposable guest profile, then run Start Amika and test scene and overlay
  behavior with Compatibility. Release acceptance remains open.

### Windows host installation

- Upgraded the current Windows account from Prototype 0.1.2 to 0.1.3.
  Inno Setup exited 0. Windows registered 0.1.3, the installed executable
  matched the audited build, and both shortcuts pointed to it. The existing
  profile directory remained in place.
- The installed executable passed a Setup launch and worker-shutdown smoke
  check with isolated data. Evidence:
  `.local/amika-host-upgrade-0.1.3-20261209155337036.log` and
  `.local/host-installed-0.1.3-20261209155421798/launch.json`.

## 2026-12-09: Open the saved companion directly

- The shortcut startup loads saved settings and avatar selection in the
  background. Valid profiles enter the Witch chat workspace through the
  existing provider admission, live scene frame, and startup receipt checks.
  A valid 0.1.3 profile with only the start receipt missing takes the same path.
- Incomplete setup opens at the first unfinished step. An automatic start
  failure surfaces the Setup retry action. Both the full companion and the
  explicit chat-without-avatar handoff dismiss Setup, center the chat window,
  and retain the shutdown owner. The fallback does not record full activation.
- 218 focused setup, launcher, settings, chat preference, and bundle tests
  passed. The final startup-focused rerun passed 23 tests. Ruff and the
  CRLF-aware diff check passed.
- Native Windows source launches showed only chat for both eligible 0.1.3
  fixtures and only Setup for a fresh fixture. The observer recorded zero
  Setup Show events on successful automatic launch. The old profile without
  a startup receipt received it after the Witch scene was ready.
  Evidence: `.local/host-startup-0.1.4/` source runs.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.4.exe` (72,815,429
  bytes, SHA-256 `791e7663207d5453ad2a1b5eca74b26da98a35f44a3ed0f798eb51de29d4ba7b`).
  The bundle and strict LGPL codec audits passed. All 234 packaged Amika
  modules matched source and the private asset check passed.
  Evidence: `.local/companion-0.1.4-final-ylorwzyt/`.
- The frozen app passed all three native startup cases with zero UI input.
  Each configured profile showed only chat and a live Witch frame. The
  fresh profile showed Setup. All three stopped their workers and exited 0.
  Evidence: `.local/host-startup-0.1.4/` frozen runs.
- Upgraded the current Windows account from 0.1.3 to 0.1.4. Inno Setup
  exited 0, the registered version and installed binary matched the audited
  package, and both Desktop and Start menu shortcuts pointed to it. The
  existing profile directory stayed in place. Installer log:
  `.local/amika-host-upgrade-0.1.4-20261209162321044.log`.
- An initial smoke invocation with hidden window flags reached Setup.
  Two native launches of the installed binary with normal window flags
  went directly to chat with isolated 0.1.3 data. The final run reused the
  same fixture directory with inherited environment, produced a 690×1024
  stage frame, and stopped its workers on exit. Evidence:
  `.local/host-startup-0.1.4/installed-complete-02/` and
  `.local/installed-normal-0.1.4-ji_i9n_l/launch.json`.

## 2026-12-09: Keep optional setup out of relaunch

- Reproduced the reported return to Vision on frozen 0.1.4. The disposable
  profile had already opened chat, with Vision and Visual commentary
  enabled and Voice off. The old launcher treated the optional commentary
  prerequisites as a reason to reopen Setup. Evidence:
  `.local/host-startup-0.1.5/frozen-014-baseline-1/`.
- Launch, provider admission, and startup receipt publication now use the
  same required setup steps: language, Witch selection, Chat, and privacy.
  Optional forms still validate their own prerequisites. The current saved
  language can change through Settings after the initial choice.
- 198 focused setup-progress, settings, avatar selection, and launcher
  tests passed. Ruff and the CRLF-aware diff check passed.
- Ten focused Setup GUI cases passed, including missing optional receipts,
  the reported Vision configuration, and the required-step recovery paths.
- The 0.1.5 source and frozen app each opened directly to Witch chat on
  two consecutive launches of the reproduced profile. Setup appeared zero
  times, the fixture saw zero provider connections, and all three saved
  file hashes matched after each run. Evidence:
  `.local/host-startup-0.1.5/` source and frozen 0.1.5 runs.
- Built and audited `.local/vm-test-kit/Amika Prototype Setup 0.1.5.exe`
  (72,803,257 bytes, SHA-256 `b4b457ac6cee9695a22ed5b5b0e64f5a8a4eba0a02e3120ce495af1b9403175f`).
  Both package audits passed, all 234 frozen Amika modules matched source,
  and the private asset check passed.
- Upgraded the current Windows account from 0.1.4 to 0.1.5. The installer
  exited 0, Windows registered 0.1.5, the installed binary matched the
  audited build, and the Start menu and Desktop shortcuts pointed to it.
  The profile directory stayed in place. Installer log:
  `.local/amika-host-upgrade-0.1.5-20261209193334453.log`.
- The installed executable passed two consecutive native launches with the
  same isolated profile that reopened Vision in 0.1.4. Windows observed
  only chat, Witch rendered live, the process made zero provider connections,
  the profile hashes matched, and all owned workers stopped.
  Evidence: `.local/host-startup-0.1.5/installed-015-1/` and
  `.local/host-startup-0.1.5/installed-015-2/`.

### Selected Witch model preflight investigation

- The reported `native_crash` comes from the Compatibility model-check
  process exiting before rendering. The selected Downloads model and
  all 23 references matched the verified portable Witch package byte for
  byte.
- Installed 0.1.5 tested that exact model in the Compatibility overlay,
  with the Setup **Test avatar** action, and in two normal chat launches
  from isolated profiles. Every run rendered Witch and stopped its workers.
  The reported crash did not recur in these checks.
  Evidence: `.local/host-startup-0.1.5/selected-download-overlay-01/`,
  `.local/host-startup-0.1.5/selected-download-test-avatar-02/`, and
  `.local/host-startup-0.1.5/selected-download-chat-01-{1,2}/`.

## 2026-12-10: Fix detached-console preflight `native_crash` (0.1.6)

- Root cause: `Amika.exe` uses `console=True`. Under a detached Windows launch
  (Start menu / Desktop shortcut / `DETACHED_PROCESS`), `_run_preflight`
  redirected OS fds `1` and `2` to `os.devnull` via `os.dup2` without rebinding
  `sys.stdout`/`sys.stderr`. When `live2d-py` printed its import banner to
  `sys.stdout`, `Py_FinalizeEx` failed to flush with
  `OSError: [WinError 1] Incorrect function` and exited with code `120`, which
  `NativeModelPreflight` reported as `native_crash`.
- Rebound `sys.stdout` and `sys.stderr` to the `os.devnull` sink in
  `src/amika/avatar/preflight.py` and `src/amika/avatar/core_preflight.py`, and
  added Windows `DETACHED_PROCESS` regression tests in
  `tests/test_avatar_preflight.py` (reproduced `120 != 0` before fix, pass
  after).
- Verified: `.venv/Scripts/pytest.exe -q tests/test_avatar_preflight.py tests/test_avatar_core_preflight.py`
  (**101 passed**) and `ruff check` passed.
- Built and audited `.local/vm-test-kit/Amika Prototype Setup 0.1.6.exe`
  (72,817,158 bytes, SHA-256
  `136ef64c5cf96b68cf02cb21588934203d0ed4a2fea8f42ad73ae5e8d2446850`,
  `Amika.exe` SHA-256
  `224691ae6bf76bdb52a81acd5d08634fe1f93dacdcd6ec5674413b1a7c2da24a`). Both
  `scripts/check_bundle.py` and strict LGPL `scripts/audit_codecs.py` exited 0.
- Upgraded the current Windows account from 0.1.5 to 0.1.6
  (`.local/amika-host-upgrade-0.1.6-20261210125410.log`, exit 0, registered
  version `0.1.6`, installed binary SHA-256 matched).
- Verified installed `0.1.6` under `DETACHED_PROCESS` with isolated profiles:
  Witch overlay rendered 95 frames (`gui_started: true`,
  `owned_avatar_workers_stopped: true`, exit 0), and two consecutive direct
  chat launches opened straight to Witch chat (`startup_window: "chat"`,
  `setup_visible: false`, `scene_frame_size: [690, 1024]`,
  `owned_avatar_workers_stopped: true`, exit 0).
- Next: clean-Windows VM install/upgrade/uninstall pass and Witch
  redistribution approval remain open for release acceptance.

## 2026-12-10 — Witch chat animation and CPU rendering (0.1.7)

- Chat targets 60 frames per second. The worker schedules against the Windows
  performance counter, skips missed deadlines, and signals the UI when a new
  frame is ready. The UI repaints the avatar region and pauses the scene stream
  while the window is hidden or minimized.
- Setup and Settings offer **Automatic (GPU or CPU)** and **CPU (software)**.
  Existing Compatibility selections use Automatic. If the hardware worker
  fails to start, Automatic retries once in a fresh software worker within the
  same startup deadline. The CPU worker uses a hash-verified Mesa llvmpipe
  driver for Qt, PyOpenGL and Live2D. Native Core keeps its separate selection.
- The CPU chat scene starts at 690×1024. Sustained expensive frames can lower
  its render resolution to 345×512. The chat window and sidebar keep their
  native resolution.
- Using the selected external Witch model on the 144 Hz Windows host, the
  instrumented chat painted 60.01 changing frames/s on the RTX 5050, with a
  16.53 ms median interval and a 19.32 ms 95th percentile. The same
  harness with the 0.1.6 worker painted 17.97 frames/s. On the i5-13450HX,
  forced software rendering measured 39.94 frames/s at fixed full resolution
  and 48.67 frames/s with adaptive resolution. These measurements each span
  approximately ten seconds. Evidence under `.local/scene-pacing/` includes
  `baseline-016`, `hardware-scene-05-qpc`, `cpu-source-017-01`, and
  `cpu-adaptive-qpc-017-01`.
- Focused suites passed for the renderer worker (169), CPU driver and
  adaptive sizing (15), and Compatibility and Native Core timing/playback
  (115). Settings and launcher coverage passed (275). These are separate
  runs with overlapping coverage. Ruff passed for `src`, `tests`, `scripts`
  and `packaging/entrypoint.py`.
- On the first frozen build, direct chat passed on hardware, forced CPU and
  simulated hardware-driver failure. Fresh data opened Setup. The long GPU
  run once reported `AVATAR_CLEANUP` even though Windows observed the
  renderer exit with code 0. An identical retry passed at 59.99 painted
  frames/s. The CPU run passed at 44.66 frames/s. The aggregate error did
  not identify the owner. Reports are in `.local/0.1.7-host-check/frozen-02/`
  and `frozen-pacing-01/` and `frozen-pacing-02/` in the same directory.
- Two deterministic regressions reproduced a race in which Qt could release
  the renderer after the controller stopped but before consuming its final
  close acknowledgement. The proxy now drains the remaining events before
  releasing its lease. All 130 proxy, isolation and recovery tests passed,
  including ordinary and reentrant close and missing acknowledgement cases.
- The final installer is `.local/vm-test-kit/Amika Prototype Setup 0.1.7.exe`
  (77,842,518 bytes, SHA-256
  `a5dedcf3efbc01f540dfdd379df2efdf6a0cda5e927935e8a423c523812b541c`).
  The bundle and strict LGPL codec audits passed. All 237 packaged Amika
  modules matched current source. The package contains the pinned software
  driver and its Mesa and LLVM notices. Build and audit evidence is in
  `.local/prototype-0.1.7-final-r2/`.
- Upgraded this Windows account from 0.1.6 to 0.1.7 and applied the final
  installer with the shutdown fix. Both installer runs exited 0. The final
  installed executable matched the audited SHA-256
  `6cfcfc0f339a04598de366b8c6d1f1c276aabf5ddcea806f043de465193a89c0`.
  Windows registered 0.1.7, both shortcuts target this executable, and the
  existing user-data directory retained its creation timestamp. Evidence is
  in `.local/0.1.7-host-check/installed-identity-final.json` and
  `host-upgrade-final.json` in the same directory.
- On the installed final build, the RTX 5050 painted 660 Witch frames in an
  11.00-second observation (60.01 frames/s, 659 sampled pixel changes). The
  first run painted at 59.97 frames/s for 5.00 seconds within an 11.00-second
  observation (27.36 frames/s overall). Its report did not record the cause
  of that gap. The repeat covered the full observation. Forced CPU rendering
  on the i5-13450HX painted 501 frames in 10.99 seconds (45.58 frames/s,
  500 changes) at 345×512. See `.local/0.1.7-host-check/installed-r2-pacing/`
  and `installed-r2-auto-repeat/` in the same directory.
- The installed build opened completed profiles directly into animated chat
  on hardware, forced CPU, and automatic fallback with a missing hardware
  driver. Windows confirmed the software driver loaded from the installed
  package and read capture affinity `0x11` on the chat window. Fresh data
  opened Setup. All installed runs exited 0, stopped their observed workers
  and made zero provider connections. See
  `.local/0.1.7-host-check/installed-r2-startup/verification.json`.
- Sustained frame rates on other CPUs and clean-machine install/upgrade/
  uninstall remain unmeasured in this run. Witch remains an external model
  pending redistribution approval.

## 2026-12-10 — Fish Audio streaming endpoint

- The 0.1.7 Voice form saved the HTTP TTS path `/v1/tts` on a WebSocket URL.
  The form now defaults to `/v1/tts/live`. The adapter uses the live path
  when it encounters the exact former default, with the same credential
  origin. Custom URLs retain their configured paths.
  [Fish Audio WebSocket reference](https://docs.fish.audio/api-reference/endpoint/websocket/tts-live)
- The WebSocket fixture reproduced the old connection target. After the
  fix, 194 provider, settings, and speech tests passed, including saved
  credentials, both Fish URL forms, custom endpoints, and adapter selection.
  Ruff and the diff check passed. These checks used fake transports.
- For the installed 0.1.7, open **Settings → Voice**, enable **Spoken
  replies**, and choose **Edit provider** under **Speech synthesis**. Set
  the Provider URL to `wss://api.fish.audio/v1/tts/live` and save the form.
  Use a new chat reply to verify speech with the existing Fish account and
  Windows output device. A new installer build and live playback remain
  unverified for this source change.

## 2026-12-10 — Witch lip sync in Automatic and CPU modes (0.1.8)

- In 0.1.7 only Native Core received playback timing. The default
  Compatibility worker rendered and chat played speech independently.
  With the selected Witch model, the pre-fix Windows fixture decoded a Fish
  Audio MP3 and advanced its playback clock while the rendered mouth stayed
  at its idle value. See `.local/lip-sync/baseline-gpu/verification.json`.
- Both backends now admit playback for the current model session. The
  Compatibility worker reads the same consumed-PCM snapshots as Native Core
  and applies the measured speech envelope to the model's declared lip
  parameters. Cancelling, muting, or completing playback restores the idle
  pose. Authored framing and gesture commands remain specific to Native Core.
- Before the change, four IPC regressions rejected valid Automatic and CPU
  playback events. The final process, proxy and playback relay suite passed
  282 tests. The focused overlay, motion, clock, and model
  binding suite passed 124 tests. The Setup and speech integration suite
  passed 58 tests, including old-session cancellation and late PCM callbacks
  for Automatic, forced CPU, and Native Core. Ruff and the diff check passed.
- The Windows source chat rendered the selected Witch on hardware and with
  the bundled software driver. An isolated Fish Audio MP3 fixture supplied
  two voiced portions and silence. The native mouth parameter rose during
  both voiced portions, stayed at idle until PCM was consumed, returned to
  idle in silence, and reset after completion. Both runs verified actual
  scene frames, acknowledged playback, and joined all owned workers. The
  local device clock was simulated. Reports are in `.local/lip-sync/fixed-gpu/`
  and `fixed-cpu/` in the same directory.
- An initial continuous device-rate test exposed an intermittent renderer
  dropout on CPU when position updates arrived every 5 ms. The command
  queue no longer rejects a command solely because of brief lock contention.
  The proxy keeps one outstanding position and one latest waiting position,
  with ordered begin, finish, and cancel events. A contention regression and
  a burst of 42 position updates verify both changes. The final 5 ms runs
  confirmed mouth motion on GPU and CPU throughout both voiced portions,
  with no delivery errors and clean shutdown. See
  `.local/lip-sync/continuous-{cpu,gpu}-final/verification.json`.
- The final 0.1.8 installer is `.local/vm-test-kit/Amika Prototype Setup
  0.1.8.exe` (77,846,750 bytes, SHA-256
  `6e6d78ef888964afa9ad49c16ede23df8911ce38a8b5611439a313c59e1181e2`).
  The bundle, strict LGPL codec, notices, and private-model audits passed.
  All 237 frozen Amika modules matched source, including the Fish Audio URL
  fix. See `.local/prototype-0.1.8-final/`.
- The staged 0.1.8 renderer passed native GPU and CPU tests with the selected
  Witch. Both showed mouth motion during the simulated Fish Audio speech,
  reset during silence and after playback, and closed cleanly. The fully
  frozen app also passed all 17 offscreen voice fixture checks. Reports are
  under `.local/lip-sync/frozen-final-{gpu,cpu}/` and
  `.local/lip-sync/frozen-voice-probe/`. The fixtures made no real provider
  requests and played no physical audio.
- Upgraded this Windows account from 0.1.7 to 0.1.8. Inno exited 0. The
  installed executable SHA-256 matched the audited build
  (`eb471a1cd3ccd9bf858517a2f0642fc9663e4f5112b32d34bc521ea0862bc7bc`),
  both Windows shortcuts target it, and the existing user-data directory
  remained in place. See `.local/lip-sync/host-identity-018.json` and
  `.local/lip-sync/host-upgrade-018.json`.
- The installed 0.1.8 opened directly into animated Witch chat with a
  disposable saved profile. Capture affinity and worker shutdown passed and
  the fixture saw zero provider connections. See
  `.local/0.1.7-host-check/installed-018-auto/auto/verification.json`.

## 2026-12-10 — Reference Witch speech expressions (0.1.9)

- Read `../my waipu/src/expressionMap.js`, `live2dCompanion.js`, and the
  decoded-audio cue path. The standard face follows the reply emotion during
  the audio cue and clears at cue end. The optional authored bank adds
  weighted face variants, body motion, timed reactions and comic effects.
  The selected external Witch model declares the reference's 18 English
  expression sidecars.
- In 0.1.8 Compatibility and CPU applied lip sync without selecting a face.
  The Native Core fallback looked for expression names from an older export.
  Both now resolve the reference expression against the loaded model's
  catalogue, with old names accepted when the model declares them. Native
  Core keeps existing bank precedence. Compatibility applies the model's
  expressions after consumed voice begins and restores its previous manual
  expression or neutral when playback ends or is cancelled.
- The Compatibility regression reproduced missing `bright-smile` and
  `furrowed-brows` calls before the patch. The final overlay, playback,
  mapping, and Core window suite passed 216 tests. A separate mapping and
  authored-controller run passed 171 tests. Ruff and diff checks passed.
- Source runs with the selected Witch rendered on GPU and forced CPU each
  passed 12 checks. Two synthetic Fish Audio replies selected `bright-smile`
  for `senang` and `furrowed-brows` for `marah`. Native Cubism sampled the
  expected mouth-form and brow values after drawing. The mouth continued
  opening with speech and the face stayed at idle before consumption and
  returned to idle after each reply. Both runs acknowledged both segments
  and shut down cleanly. The providers and playback clock were simulated.
  See `.local/witch-expressions-019/{gpu-probe-1,cpu-probe-2}/verification.json`.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.9.exe` (77,825,279
  bytes, SHA-256
  `dad772f8222e7c6c1dc99bd8819138a075c330be25bab4896e834c0acd14195f`).
  All 237 frozen Amika modules matched source. Bundle, strict LGPL codec,
  notice and private-model audits passed. See `.local/prototype-0.1.9/`.
- The staged Automatic startup selected software while the prior app and
  packaging work were running. Animated direct chat, saved fixture data,
  capture exclusion and shutdown passed. The test expected hardware, so it
  recorded a renderer-mode mismatch. See
  `.local/0.1.7-host-check/frozen-019-auto/auto/verification.json`.
- Upgraded this Windows account from 0.1.8 to 0.1.9. Inno exited 0. Windows
  registered 0.1.9, both existing shortcuts resolved to the audited executable
  (`9ecf324a17bfe2d99c04eb251c125997d0441163926c33e946d42ddccf82d9ef`), and the
  user-data directory stayed in place. The installed Automatic smoke opened
  directly into Witch chat on hardware, reported 60.45 painted frames/s in
  its short sample, confirmed capture affinity and shutdown, and made zero
  provider connections. Evidence is in `.local/witch-expressions-019/` and
  `.local/0.1.7-host-check/installed-019-auto/auto/verification.json`.

## 2026-12-10 — Compatibility motion between frames (0.1.10)

- Read the reference `live2dCompanion.js` update loop and animation defaults.
  It uses exponential lip easing at 14/s and a 50 ms animation-delta cap.
  It composes idle clips, speech gestures, synthetic tracking and torso
  offsets after expressions and before physics. In 0.1.9 Automatic and CPU
  used immediate PCM amplitude and native blink, breath and physics.
- Compatibility now shares the existing authored pose and speech controllers.
  It reads only the model's supported head, gaze, brow and body controls,
  preserves recorded idle where present, and applies offsets to the fresh
  Cubism frame before physics. Both CPU and hardware modes use the same
  14/s mouth easing between confirmed device updates and on natural release.
  Cancellation clears residual mouth motion and retired models start fresh.
- The focused overlay, smoothing, authored pose and playback suites passed
  327 tests. The adapter and its controller regression run passed 152.
  Ruff and the diff check passed.
- The Windows A/B replay used the selected external Witch and simulated Fish
  Audio, chat, and device snapshots. The eleven baseline source modules in
  the animation path matched the frozen 0.1.9 code. Its mouth went through
  the 10–90% range in one frame, and its gaze and two torso axes were static
  in the fixture. 0.1.10 rendered 6–9 intermediate mouth levels across
  rises and releases of 155–171 ms. Gaze and all torso axes moved in idle
  and speech. Both hardware and forced CPU passed all 18 candidate checks,
  including facial expressions, mute, playback acknowledgement and shutdown.
- Idle scene presentation in the same fixture was 59.92 → 60.09 FPS on
  the RTX 5050 and 36.06 → 36.88 FPS in forced CPU mode. The corresponding
  95th-percentile intervals were 19.98 → 21.84 ms and 39.93 → 34.92 ms.
  These are host measurements. The reference was read only. Reports are
  in `.local/witch-motion-0110/` under `baseline-{gpu,cpu}-1` and
  `candidate-{gpu,cpu}-1`.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.10.exe` (77,859,956
  bytes, SHA-256
  `603b1a8365c219fbeedb82a4b5c3a68263a3c9e5cf1fadac13c73b92fb4a8366`).
  All 238 frozen Amika modules matched source, including the motion
  adapter, mouth controller and overlay. Bundle, codec, notice and private
  asset checks passed. See `.local/prototype-0.1.10/delivery.json`.
- Upgraded this Windows account from 0.1.9 to 0.1.10. Installer exit was 0,
  the saved profile directory stayed in place and both shortcuts resolve
  to the audited binary (`277fec82feed1e5e479090239d31ecad1687a7153d2e62fb073c28fd7fde45bd`).
  The installed hardware smoke opened directly to animated chat, confirmed
  capture exclusion and shutdown, and painted 58.17 FPS in its short
  sample. Its fixture made zero provider connections. Evidence is under
  `.local/witch-motion-0110/host-*.json` and
  `.local/0.1.7-host-check/installed-0110-auto/auto/verification.json`.

## 2026-12-11 — Progressive Fish Audio (0.1.11)

- Ported the reference's opt-in `progressivePlayback` path. **Start playback
  earlier** in the Fish Audio speech settings requests 44.1 kHz mono PCM16.
  The speech worker forwards a bounded 120 ms prefix or a successfully
  finished shorter sentence to one Windows playback session. The LLM and
  subsequent Fish chunks can progress during playback.
- The growing stream retains one sentence identity, verifies monotonic device
  consumption, and waits for successful provider closure, the trailing pause,
  native drain and worker cleanup before acknowledging speech. Stop and mute
  cancel the device and provider. The avatar receives live consumed-PCM levels
  and keeps the active speech and model identities. Encoded playback remains
  available when the Fish setting is off.
- The speech, provider cleanup, chat, and memory run passed 92 fixture tests.
  This includes delivering the 120 ms prefix before the gated provider tail,
  preserving split sample bytes, refusing an early receipt, starting short
  sentences, and cancelling on mute. Qt and avatar relay checks passed 70.
- The final combined provider, settings, speech, WASAPI, memory, and avatar
  run passed 504 tests. Ruff and diff checks passed. Progressive speech holds
  one bank expression across refills and uses the consumed audio level. The
  buffered path retains its prepared full-sentence rhythm.
- With the same silent PCM and intentionally delayed simulated provider tail,
  Windows first consumed progressive voice after 412 ms against 2,018 ms
  buffered in source. With the audited frozen worker the figures were 395 ms
  and 2,105 ms. The progressive worker resumed after a forced starvation,
  drained all 71,001 frames including the final pause, and exited before the
  playback receipt. The malformed-tail fixture produced no success receipt.
  These are native device-clock measurements with fixture providers and
  silent audio. See `.local/fish-progressive-0111/`.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.11.exe` (77,872,173
  bytes, SHA-256
  `49e60d1f2a82e54dfa76ddde78e160fad75a21f15c0ce6bf5f11a5533427f292`).
  All 239 packaged Amika modules matched source. Bundle, codec, notices and
  private-model audits passed. See `.local/prototype-0.1.11/delivery.json`.
- Upgraded this Windows account from 0.1.10 to 0.1.11. The installer exited 0,
  the profile directory stayed in place, and both shortcuts resolve to the
  audited executable (`a80569e867f1f2c52df64f44c893bfa420239e03f606c5e34ee7d3f9e3510f88`).
  The installed build opened directly into Witch chat with a disposable
  saved profile. Capture exclusion, hardware rendering and shutdown passed
  with zero provider connections. See `.local/fish-progressive-0111/host-*.json`
  and `.local/0.1.7-host-check/installed-0111-auto/auto/verification.json`.

## 2026-12-11 — Vision Monitor Apply and Close (0.1.12)

- Reproduced the Windows exit with a fixture camera and a running Qt event
  loop. The hidden Setup wizard owned the visible chat. The independent
  Vision Monitor counted as the last primary window, so closing it emitted
  `lastWindowClosed` and ended the event loop. Chat now owns each monitor,
  and the monitor opts out of Qt's quit-on-close behavior.
- **Apply / Terapkan** saves the permitted screen region and preferred camera
  fingerprint through the versioned settings transaction. Saving runs off the
  GUI thread and finishes if the monitor closes immediately. **Close / Tutup**
  and the title-bar **×** discard subsequent edits. Closing the last monitor
  still releases continuous capture and clears its visual context.
- The combined Vision, settings, chat preferences, tray and launcher fixture
  run passed **828 tests**. It covers camera selection, a live event loop
  after monitor closure, reopening, active chat and capture during Apply,
  competing drafts and retry after a write failure. Ruff passed on the
  changed modules and tests. See `.local/vision-0112/pytest-final.log`.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.12.exe` (77,865,520
  bytes, SHA-256
  `7fe3f4f680f7fe4704deefe46b594f835dc3e52d7e9a66abcc4fcae8ba819e06`).
  All 239 frozen Amika modules matched source. Bundle, codec, notices and
  private-model audits passed. The frozen Vision probe passed **17/17**
  fixture checks, including last-monitor cleanup. See
  `.local/prototype-0.1.12/delivery.json` and
  `.local/prototype-0.1.12/frozen-vision/report.json`.
- The audited Windows executable passed **7/7** native UI automation checks
  with a disposable saved profile, hidden Setup and visible Witch chat. Apply
  saved a 405-pixel region. Closing after editing it to 512 and reopening
  restored 405. Both close controls kept chat visible, and closing chat
  exited with code 0. Camera selection used deterministic fixtures in the
  regression suite. See `.local/vision-0112/frozen-ui-0973d750/verification.json`.
- Upgraded this Windows account from 0.1.11 to 0.1.12 in place. The installer
  exited 0 without requesting a reboot. All 539 installed application files
  matched the audited bundle byte for byte. The Desktop and Start menu
  shortcuts resolve to the upgraded executable. The saved profile directory
  retained its creation time. See `.local/vision-0112/host-upgrade.json`
  and `.local/vision-0112/host-identity.json`.
- The installed executable passed all seven Vision Monitor UI checks with
  an isolated profile, including Apply, both close controls and clean chat
  shutdown. The first disposable launch reached Setup. Relaunching that same
  fixture opened chat with Setup hidden and stopped all owned workers on exit.
  The initial cause was not established. See
  `.local/vision-0112/installed-ui-b3680777/verification.json` and
  `.local/vision-0112/installed-ui-c33196a3/relaunch.json`. Selecting the
  user's physical camera remains a separate device check.

## 2026-12-11 — Keep Vision capture active in chat (0.1.13)

- **Camera** and **Share screen** start local capture independently. Chat shows
  a source as active after receiving a fresh frame. Closing Vision Monitor with
  **Tutup** or **×** releases the preview and camera picker. Reopening attaches
  previews to the same workers. Last-chat exit shuts down capture. All three
  switches start off at the next launch.
- **Continuous Vision** controls automatic scene descriptions for both sources.
  Turning it off cancels automatic analysis and invalidates passive chat
  context. An explicit visual question can still request a fresh image.
  Provider errors leave healthy local capture available. **Apply** saves the
  preferred camera and region. Saving a single camera or screen permission in
  **Settings → Privacy** releases the revoked source and keeps the other live.
- The source Vision, chat routing, commentary, tray and settings run passed
  **902 tests**. An additional chat preferences, sidebar, settings wizard,
  Setup and launcher run passed **169 tests**. These used isolated profiles
  and deterministic provider/device fixtures. See
  `.local/vision-0113/vision-tests.log` and
  `.local/vision-0113/privacy-launch-tests.log`.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.13.exe` (77,877,921 bytes,
  SHA-256 `2f613d998c84d37d8acac65f9125e9e3a42454d2eeff141b7a8fc01c7e4886ed`).
  The bundle, codec, notices and private-model audits passed. All 239 frozen
  application modules matched source. Frozen Vision passed 22/22 and chat
  Vision passed 12/12. The commentary probe passed 24/24 on its third run.
  On two earlier runs, two private-guidance assertions missed the real-time
  freshness deadline. A single-core trace reproduced the expiry while both
  capture selections stayed current. All attempts and the trace are listed in
  `.local/prototype-0.1.13/delivery.json`.
- **Windows upgrade.** Upgraded the current user from 0.1.12 to 0.1.13.
  Inno exited 0 and all 539 installed application files matched the audited
  bundle. The Desktop and Start menu shortcuts launch the upgraded executable.
  The existing profile directory and the bytes of the settings, DPAPI
  credential store, setup progress and renderer selection were preserved.
  See `.local/vision-0113/host-upgrade.json`.
- **Installed app and screen capture.** The upgraded executable passed all
  14 Windows UI checks with a disposable saved profile. It opened chat directly,
  saved the capture region with **Apply**, and kept sampling an owned window
  after using **Close** and **×**. Reopening restored the enabled switch.
  The source switched off, chat exited cleanly, and all three switches were
  off on the next launch. The test observed zero provider connections.
  See `.local/vision-0113/installedui-fce182b0/verification.json`.
- **Physical webcam on this Windows PC.** The staged and installed executables
  each passed 10/10 checks with the one hardware webcam matching the saved
  camera fingerprint. With an isolated Indonesian profile and Continuous
  Vision off, the native **Kamera aktif** indicator stayed fresh for seven
  seconds after **Tutup**, beyond the five-second frame expiry. Reopening
  showed the source enabled. Switching it off cleared the indicator and chat
  exited cleanly. Both runs observed zero provider connections. Windows did
  not expose a separate per-process camera-use marker. The LED was unobserved.
  See `.local/vision-0113/physicalcamera-b43c399a/verification.json`
  (installed) and `.local/vision-0113/physicalcamera-ae27fcce/verification.json`
  (staged).

## 2026-12-11 — Saving Fish Audio playback settings (0.1.14)

- Reproduced **Settings could not finish. Preserve the draft and retry.** with
  isolated Windows profiles. An avatar-settings lock could block the editor's
  reread of Setup progress after committing the Voice form. A settings-file
  lock could block the same save before committing.
- The Settings editor receives its exact committed document without rereading
  Setup. The save waits briefly for a contended settings lock, then reports a
  specific retry message if the lock persists. The draft remains editable.
- The settings and chat-preferences suite passed **282 tests**. Five additional
  isolated native Qt and DPAPI checks exercised the Fish Audio Voice form.
  They verified one revision per save, draft preservation under contention,
  and unchanged credential ciphertext and Setup receipts. No provider
  connections were made. See `.local/fish-save-diagnosis/settings-tests.log`
  and `.local/fish-save-diagnosis/agent/fixed-58fc056a/report.json`.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.14.exe` (77,873,514
  bytes, SHA-256 `e53817995c272284c8b021f7e4129a15c44d3a58eabd0c65586605b4c1bd89cd`).
  The initial collection ran out of disk space. A fresh staging tree reused
  537 byte-identical dependencies. All 239 frozen Amika modules matched
  source, and the bundle, codec, notices and private-model audits passed.
  Frozen Settings passed **33/33** with Windows DPAPI and fixture providers.
  See `.local/prototype-0.1.14/delivery.json`.
- Upgraded the current Windows user from 0.1.13 to 0.1.14 in place. Inno
  exited 0 without a reboot. All 539 installed application files matched
  the audited build. The Desktop and Start menu shortcuts target the
  upgraded executable. The profile directory and the bytes of settings,
  encrypted credentials, setup progress and renderer selection were
  preserved. See `.local/prototype-0.1.14/host-upgrade.json`.
- The installed executable passed **33/33** native Settings checks using
  a disposable profile, Windows DPAPI and mocked provider transports. All
  windows and workers closed, and the process exited 0. See
  `.local/prototype-0.1.14/installed-settings/data/report.json`.

## 2026-12-11 — Preserve the credential file during Voice saves (0.1.15)

- Reproduced **Settings storage is unavailable. Check access and retry.**
  with native Settings and Windows DPAPI in two isolated profiles. Windows
  reported error 5 when replacing identical `secrets.dat` bytes while the
  file was read-only or a reader denied deletion. The save rolled back and
  the draft stayed editable. The exact cause of the reported PC failure
  remains unconfirmed.
- The transaction now skips byte-identical files and retains the journal
  and recovery checks for both files. Both Windows reproductions saved
  successfully with the restriction still active. The stored key and
  credential bytes were preserved. Passed 141 related tests and the
  focused recovery regression. See `.local/fish-save-diagnosis/agent/`
  reports `windows-write-ce130ff0` and `windows-write-fixed-af51a9fc`.
  The final 0.1.15 source passed all 62 transaction, settings foundation
  and settings runtime tests.
- Built `.local/vm-test-kit/Amika Prototype Setup 0.1.15.exe` (77,871,130
  bytes, SHA-256 `650542ab83677762bae4b78f4bb6231ec4dfaada713d22eaaaa5560061c1d22c`).
  All 239 frozen application modules and 539 payload files passed verification.
  Bundle, codec, notice and private-asset audits passed. The frozen Settings
  probe passed **33/33** with real Windows DPAPI and mock providers.
  See `.local/prototype-0.1.15/delivery.json`.
- Upgraded this Windows account from 0.1.14 to 0.1.15. Inno exited 0
  without a reboot. All 539 installed files matched the audited build.
  Both shortcuts target the new executable, and the profile directory
  and saved configuration files were preserved byte for byte.
  See `.local/prototype-0.1.15/host-upgrade.json`.
- The installed executable passed **10/10** native Voice UI checks using
  a disposable Fish Audio profile. **Start playback earlier** saved once
  while a Windows file handle blocked replacement of the encrypted key.
  The key, encrypted bytes and Setup receipt were preserved. The app and
  workers exited cleanly, with zero provider connections. See
  `.local/fish-save-diagnosis/agent/voice-ui-7460eb05/report.json`.

## 2026-12-12 — Voice provider edit diagnosis on 0.1.15

- Reproduced the reported storage banner in the installed app with an
  isolated Fish Audio profile when Windows blocked replacement of
  `settings.json`, or when a changed key required replacing a blocked
  `secrets.dat`. The instrumented source fixtures reported WinError 5 in
  both cases. The draft and both files were preserved.
- In the installed app, **Edit provider** saved with a blank key or the
  same key while the credential file was held open. A different key
  saved with unrestricted storage. No provider connections occurred.
  Evidence is under `.local/fish-save-diagnosis/agent/`
  (`edit-provider-f065ed3b` and the five installed Voice UI runs).
- Windows granted the installed profile folder and both files the
  access used for replacement at the time of the check. The
  filename-only live trace recorded no settings operations before
  its deadline. The failed operation from the reported save remains
  unconfirmed. See `.local/fish-save-diagnosis/save-events-d68b4749.json`.
- With the installed app open, a live file trace observed removal of the
  temporary transaction journal followed by release of the write locks.
  The saved settings and credential file timestamps retained their previous
  values. The failure points to preparation of the journal, before either
  saved file is replaced. Windows file notifications do not identify the
  failing syscall or its return code. The second trace captured a brief
  service lock with no journal or saved-file changes. See
  `.local/fish-save-diagnosis/save-events-4cff1c6e.json` and
  `.local/fish-save-diagnosis/save-events-60e6b7ca.json`.

## 2026-12-12 — Report the operation behind a failed Settings save (0.1.16)

- Settings now reports whether the save failed while preparing its journal,
  updating settings or encrypted credentials, or committing the journal.
  Atomic writes distinguish opening, writing, flushing, syncing, closing,
  and renaming a temporary file. The banner includes the numeric Windows
  error or OS errno when available. Read and lock errors also retain an
  operation and numeric code. The banner takes no paths, raw exception text
  or form contents.
- All **137** core, transaction, Settings runtime and wizard tests passed.
  A forced journal rename failure reports its phase and error 32 in the
  Settings banner. The regression verifies the original settings bytes
  and the removal of the temporary file and writer locks. See
  `.local/fish-save-diagnosis/diagnostic-0116-tests.log`.
- Built and audited `.local/vm-test-kit/Amika Prototype Setup 0.1.16.exe`
  (77,885,033 bytes, SHA-256
  `2a486b2af99842103c7d0780503ed2c1df67bc617ddc5873759a3e4886a946a2`).
  All 239 frozen modules matched source. The frozen Settings probe passed
  **33/33**. A separate Windows sharing test with the archived application
  modules reported Windows error 5 for the blocked settings-file rename.
  The previous settings survived, and a retry succeeded after the handle
  closed. See `.local/prototype-0.1.16/delivery.json`.
- Upgraded this Windows account from 0.1.15 to 0.1.16. The installer exited
  0 without a reboot. All 539 installed application files matched the build,
  both shortcuts target it, and the saved profile configuration files
  retained their bytes. The next live save will determine the user-specific
  error. See `.local/prototype-0.1.16/host-upgrade.json`.

## 2026-12-12 — Settings saves through Windows sharing conflicts (0.1.17)

- The user's 0.1.16 Settings banner identified the temporary journal rename
  during preparation and Windows error 32. A disposable Windows fixture
  reproduced that exact banner by holding the prepared journal's temporary
  file open without delete sharing for 400 ms.
- Saves with unchanged credentials now atomically replace `settings.json`
  while holding the existing transaction locks. Credential changes still
  use the two-file journal, and recovery runs before either save path.
  Settings replacements retry the same temporary file for up to 1.25 s
  on Windows sharing and lock violations.
- All **356** Settings, core and renderer-selection tests passed. Five live
  Windows file-sharing checks with disposable profiles passed. The settings
  update succeeded with a brief sharing violation and with a journal
  replacement blocker armed. A credential update succeeded after its journal
  handle closed. Persistent locks preserved settings, credentials and the
  draft. The fixtures made zero provider connections.
  See `.local/fish-save-diagnosis/sharing-0117-tests.log` and
  `.local/fish-save-diagnosis/agent/journal-sharing-fixed-211c3f8d/report.json`.
- Built and audited `.local/vm-test-kit/Amika Prototype Setup 0.1.17.exe`
  (77,871,912 bytes, SHA-256
  `731362b921e3a8c5473fd16e7e37f5e28eb4dfa7e5ab2ddbb333bb25b05b7086`).
  All 239 frozen modules matched source and the frozen Settings probe
  passed **33/33**. The archived 0.1.16 modules reproduced the journal
  rename failure. The archived 0.1.17 modules saved the same Voice change
  without writing a journal and recovered after a 450 ms sharing lock.
  See `.local/prototype-0.1.17/delivery.json`.
- Upgraded this Windows account from 0.1.16 to 0.1.17. Inno exited 0
  without a reboot. All 539 installed files matched the audited build,
  both shortcuts target it, and the saved profile configuration files
  retained their bytes. See `.local/prototype-0.1.17/host-upgrade.json`.

## 2026-12-12 — Qt Quick trial in native chat

- The source launcher accepts `--scene-trial widgets` or `--scene-trial qt-quick`
  with an explicit Witch model and a fresh repository `.local` data directory.
  Qt Quick draws Witch into an OpenGL texture at the display's pixel density.
  Drag Witch with the left mouse button. Her position stays proportional on
  resize, clips to the scene, and resets in a new trial. Both presenters use
  the same Compatibility motion and playback code. Qt Quick uses the basic
  render loop for reliable teardown in the PySide6 window container.
- Three alternating Windows Widgets/Qt Quick pairs used the same Witch
  snapshot, RTX 5050 Laptop GPU, 1280×780 chat, 100% scale, 144 Hz display and
  60 FPS cap. Each idle and speaking workload had five seconds of warm-up and
  30 seconds of measurement. Widgets records fresh-buffer paints and Qt Quick
  records swaps after a new avatar draw. Speech uses a fixture PCM clock.
  Widgets drew 690×1024 RGBA buffers and Qt Quick drew 762×1131 textures.
  All six runs completed and released their workers.

| Workload | Widgets / Quick minimum FPS | Widgets / Quick median p95 | Widgets / Quick median p99 | Widgets / Quick gaps over 25 ms |
| --- | ---: | ---: | ---: | ---: |
| Idle | 59.93 / 57.43 | 18.79 / 25.52 ms | 20.11 / 29.56 ms | 2 / 313 |
| Speaking | 60.00 / 59.93 | 18.42 / 26.18 ms | 19.22 / 29.16 ms | 0 / 324 |

- Live Windows checks used the same Witch at 100% and at a simulated 150%
  with `QT_SCALE_FACTOR=1.5`. At 150%, Qt Quick drew at its 932×1383 target.
  Widgets enlarged a 689×1024 frame to 931×1383. Screenshots show sharper
  linework in the Qt Quick scene. Drag, edge clamping, fresh-trial placement,
  chat typing, avatar alpha over both backgrounds and shutdown passed at both
  scales.
  Excluding the chat exposed only the owned underlay in the GDI sample.
  Fixture PCM drove native mouth movement and the `bright-smile` expression.
  Muting returned Witch to idle. Reports and screenshots are under
  `.local/qt-quick-visual/`.
- The existing Windows software overlay rendered Witch using Mesa llvmpipe.
  It drew 177 frames during a 4.5-second smoke check and released the renderer
  and workers. See `.local/qt-quick-visual/cpu-overlay-a/report.json`.
  All **443** focused tests passed. Ruff passed for the changed Python files.
- The trial missed the performance gate. Idle p95 rose 35.8% and Qt Quick
  had more gaps in both workloads. Delivery is a source preview. Run from the
  repository and choose a fresh `.local` directory for every launch.

  ```powershell
  & .venv/Scripts/python.exe -m amika --scene-trial qt-quick --avatar '.local/vm-test-kit/Witch-VM/魔女.model3.json' --data-dir .local/qt-quick-preview
  ```

  Add `--report .local/qt-quick-preview/timing.json` for a timed run. Raw
  results and the comparison are under `.local/qt-quick-trial/series/`.

## 2026-12-12 — Witch torso gestures during streamed speech

- Progressive Fish Audio now schedules the reference's authored nods, tilts,
  and weight shifts from the consumed PCM level. The zero-energy cue used for
  a growing stream previously supplied emotion without triggering gestures.
  The shared scheduler carries an active pose across short refills and pauses
  its speech timeline while PCM consumption stalls. The existing playback
  identity governs mute and cancellation.
- The real Windows Widgets scene compared the same seeded Witch with the
  streamed gesture scheduler disabled and enabled. A 2.16-second synthetic
  voice stream arrived in 120 ms refills. Post-draw torso X/Y/Z spans rose
  from **1.74 / 2.74 / 2.34** to **6.92 / 9.48 / 8.03** parameter units on
  the RTX 5050. Idle spans were comparable. Natural completion and mute
  released lip sync, and both runs closed their renderer workers cleanly.
  The probe used fixture PCM with simulated device consumption.
- Forced CPU rendering with Mesa llvmpipe passed all seven playback and
  shutdown checks. Its 77 speaking frames moved on all three torso axes.
  The working probe installs its frame instrumentation after driver selection.
  See `.local/speech-body-motion/seeded-software-final/report.json`.
- All **714** focused speech, renderer, and playback tests passed. The Core
  regression checks torso movement after physics, hold and resume, silence,
  and release on mute. Ruff and the diff check passed.
- Run this source check from the repository with a new probe name. It opens
  an isolated chat with the local Witch model and replays fixture speech.

  ```powershell
  & .venv/Scripts/python.exe .local/speech-body-motion/compare.py check-witch-motion
  ```

  Evidence is under `.local/speech-body-motion/` in `comparison.json`,
  `seeded-control/report.json`, and `seeded-candidate/report.json`.

## 2026-12-12 — Streamed speech motion Windows upgrade (0.1.18)

- Built `.local/prototype-0.1.18/Amika Prototype Setup 0.1.18.exe`
  (77,880,420 bytes, SHA-256
  `778bf899f66d8ee646e646582838710f61ee2ab8e46338f37f929b9162aa7306`).
  All 240 frozen Amika modules matched source. The bundle, strict LGPL codec,
  notices, and private-model audits passed.
- With the same progressive PCM fixture, the 0.1.17 archive scheduled zero
  speech gestures and the 0.1.18 archive scheduled two and moved all three
  torso axes. The packaged voice probe passed 17/17 fixture checks. The
  packaged Witch overlay rendered 111 frames on the RTX 5050 and closed all
  workers. Evidence is in `motion-proof/`, `frozen-voice/`, and
  `frozen-witch.json` under `.local/prototype-0.1.18/`.
- Upgraded this PC from 0.1.17 to 0.1.18 in place. Inno exited 0 and required
  no reboot. Windows registered 0.1.18, all 539 installed application files
  matched the audited bundle, both shortcuts target the updated executable,
  and the existing profile directory is present. The installed `--doctor`
  ran with only Windows directories on PATH. See
  `.local/prototype-0.1.18/host-upgrade.json` and `installed-doctor.json`.

## 2026-12-17 — Draggable & DPI-sharp Widgets (0.1.19) and Godot desktop/wallpaper prototype

- Added left-button Witch dragging with normalized clamping, resize
  proportionality, cursor feedback, and `reset_avatar_position()` to
  `src/amika/ui/companion_scene.py`.
- Raised `SceneFrameBuffer` bounds to **1536×2048** (`src/amika/avatar/scene_frames.py`)
  and wired a validated `scene_size` command across `render_process.py`,
  `avatar_proxy.py`, `avatar_loader.py`, `scene_binding.py`, and
  `companion_scene.py` so GPU chat frames render at the pane's physical DPI
  resolution instead of fixed `690×1024`.
- All **224** focused scene/renderer/playback tests and `ruff check` passed.
  Live Windows checks with the local Witch model passed drag and DPI sizing
  at 100% (`762×1131`, **60.28 FPS** over 301 frames) and `QT_SCALE_FACTOR=1.5`
  (`932×1383`, **59.83 FPS** over 299 frames). See
  `.local/prototype-0.1.19/live-widgets/`.
- Built and audited `.local/prototype-0.1.19/Amika Prototype Setup 0.1.19.exe`
  (77,896,283 bytes, SHA-256
  `a19fb01ab7a37300a3eedd7c2abeb1bb32f4191cdae0b13c51627140c2119967`,
  executable SHA-256
  `df965e602800730ebacfe6ada4810a2885fce9d2f9b4aacfda0ffe256899d179`).
  All 240 frozen Amika modules matched source; bundle, strict LGPL codec,
  and private-model audits passed. Upgraded this PC from 0.1.18 to 0.1.19 in
  place: Inno exited 0 without reboot, Windows registered 0.1.19, all 539
  installed files matched the audited bundle, Desktop and Start menu shortcuts
  are present, the existing profile directory is preserved, and installed
  `--doctor` passed with Windows-only PATH. See
  `.local/prototype-0.1.19/host-upgrade.json` and `installed-doctor.json`.
- Added Windows `WorkerW` wallpaper parenting (`src/amika/desktop/wallpaper.py`)
  and authenticated loopback supervisor (`src/amika/desktop/godot_bridge.py`)
  with **6/6** passing deterministic tests and clean `ruff check`.
- Staged and verified the isolated Godot 4.8 (`gl_compatibility`, RTX 5050) +
  GDCubism v0.11.0-5.r.5 + Live2D Cubism Core 5-r.5 prototype under
  `.local/godot-desktop-prototype/` (`MANIFEST.json` records hashes/licenses).
  Live Windows `--auto-demo` with the local Witch model passed: transparent
  floating launch (`60.0 FPS`), `WorkerW` wallpaper attach behind desktop
  icons (`60.0 FPS`), detach back to floating (`57.0–60.0 FPS`), fixture
  lip-sync/torso/head pose streaming, and clean shutdown (`Shutdown clean: True`).
  Fixed `godot_bridge.py` to pass `DEVNULL` stdio (avoiding Godot's piped-stdio
  startup stall on Windows).

## 2026-12-21 — Fix `scene_size` ACK timeout causing "Witch is unavailable" (0.1.20)

- Root cause in 0.1.19: `RendererProcess` tracks every outgoing command in
  `pending` with a 5-second ACK deadline (`src/amika/avatar/render_process.py`),
  but the new `scene_size` command did not emit an acknowledgment. Five seconds
  after chat opened, the pending deadline expired with `timeout`, killing the
  renderer child; automatic recovery resent `scene_size`, timed out again, and
  left chat showing `"Witch is unavailable. Restart Amika to try again."`.
- Added `scene_size_ack` admission in `_event()`, pending matching in
  `_attempt()`, and emission in `_run_renderer()` (`src/amika/avatar/render_process.py`),
  plus ACK validation in `tests/test_avatar_scene_frames.py`.
- Verified with `pytest` (`test_avatar_scene_frames.py`, `test_avatar_render_process.py`,
  `test_companion_scene.py`, `test_scene_binding.py`), `ruff check`, and an
  8-second live Windows Widgets check with mid-run resize (398 frames across
  `762×1131` → `703×1044`, zero failures or status errors).
- Removed work-area edge clamping on desktop overlay drag/resize
  (`src/amika/avatar/overlay_editor.py`) and saved placement restore
  (`src/amika/desktop/avatar_placement.py`) so Witch can cross monitor edges
  and the taskbar; `reset_bounds()` still snaps back onto the visible screen.
- Added mouse-wheel zoom (`0.35×`–`3.0×`, `MIN_AVATAR_ZOOM`/`MAX_AVATAR_ZOOM`)
  to `CompanionScene` (`src/amika/ui/companion_scene.py`), scaling both bounds
  and DPI `desired_scene_size()` and expanding pan range when zoomed in.
- Verified with `pytest` (**95 passed** across overlay editor, placement,
  companion scene, scene binding, scene frames, and display suites) and clean
  `ruff check`.
- Built and audited `.local/prototype-0.1.20/Amika Prototype Setup 0.1.20.exe`
  (77,905,971 bytes, SHA-256
  `42cbf1fb523caca60ec68e2472d6efa432f812506b9342dd2f3d19e18d4e3516`,
  executable SHA-256
  `7b3dbde074e4fcd808c02e5595c1b65893d181890acdd9ca32b26224911cdb9c`).
  All 240 frozen Amika modules matched source; bundle, strict LGPL codec, and
  private-model audits passed. Host upgrade of `%LOCALAPPDATA%\Programs\AmikaPrototype`
  to 0.1.20 awaits user run/confirmation.

## 2026-12-27 — Personality settings and optional component setup (0.1.20 prototype)

All eight implementation tasks in `claude-plan.md` are present on
`codex/python-migration`. No separate `PLAN.md` was found.

- Settings → Personality supports Default, Guided and Advanced modes in English
  and Indonesian. Settings schema 1 remains compatible with existing profiles.
  Saving or resetting updates the next Surface and Deep turn in an open chat.
  Offscreen Qt chat with a mock transport covered all three modes, including
  JSON emotion metadata. No live provider was contacted.
- Engine review, installation, diagnostics, managed image recovery and memory
  use the selected storage folder. Changing it leaves existing files in place.
  Inno defaults to core only and can pass sd.cpp and BGE choices to a native
  component review. Each download needs explicit consent and license approval.
  Prototype and release launchers use their own data folders and markers.
- `scripts/build_r2_manifest.py` builds a validated catalog offline. Tested the
  [documented mappings](docs/native-managed-engines.md) with synthetic files.
  No upload or change to the bundled catalog was made.
- Restored the CPU avatar's 690 × 1024 default independently of GPU frame
  limits. Made the offline engine probe use fixture disk capacity at install
  time. The real installer continues to check available disk space.

### Verification

- `.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --tb=short -rs`
  ran all 252 test modules in 21 serial batches with isolated temporary paths
  and offscreen Qt. The final sweep had 9,233 passes, one failure and seven
  skips. The offline probe queried real free space despite synthetic hardware.
  After fixing that fixture and adding a regression assertion, the entire
  affected batch passed (471 passed, 2 skipped). Combined result across the
  latest batches is **9,234 passed, 7 skipped, 0 failed**. All skips require
  Windows symbolic-link privileges. See `.local/plan-20261227/suite-final/`,
  including `batch12-verified.log`.
- `.venv/Scripts/ruff.exe check src scripts tests packaging` passed.
- Built `packaging/amika.spec` with PyInstaller and the staged LGPL codec
  candidate. `scripts/check_bundle.py` and `scripts/audit_codecs.py` passed
  with `--codec-candidate .local/codec-replacement-20261129/candidate`. All
  242 frozen Amika modules and the prototype entrypoint matched source.
- Source and frozen `--engine-probe` reports matched on all 44 fixture checks.
  Frozen `--install-components --smoke-test 1200` with isolated `--data-dir`
  showed review once for a pending Vulkan selection, skipped it after dismissal
  and ignored malformed input. All three runs reached Setup and shut down
  cleanly without creating an engine store or downloading models.
- Inno Setup compiled `packaging/amika.iss` against the freshly audited bundle.
  The prototype executable at `.local/plan-20261227/dist/Amika/Amika.exe`
  is 9,828,938 bytes with SHA-256
  `21d70c70bd4d0dbabfdf4a9b822d0cb2251436200950fefa1c1839b6bac6237a`.
  The installer at `.local/installer-components-test/Amika-Components-Test.exe`
  is 77,912,745 bytes with SHA-256
  `ff56345d0d7a36908633d45876f256e097b17e6f7aa253115f5ba09c7f34ada7`.

### Remaining verification and release gates

- The installer was compiled only. Interactive checks of core defaults, folder
  visibility, space preview, cancellation and post-install handoff remain open.
  Clean Windows install, startup, upgrade and uninstall also remain open.
- BGE needs a compatible bootstrap catalog. Real model downloads, device tests,
  R2 publication, distribution approvals and release acceptance remain separate.

## 2026-12-28 — R2 image engine catalog (0.1.20 prototype)

- The prototype uses a pinned schema-4 catalog for 16 public HTTPS downloads
  under `https://buckets.amika-is.me/v1`. Publisher credentials stay outside
  Amika. The offline builder reproduced the bundled catalog byte for byte
  from the 24,385,024,629 staged bytes. Its SHA-256 is
  `d5fee25179511044f68b8e2e1ce80feb5d018c7d966743690108cdb631f31706`.
- Vulkan uses `master-1348-d0c29f3`. CUDA 12 retains `master-1010-bb6a0cc`
  and cudart 12.8.1. The ComfyUI plan includes the portable runtime, extractor,
  GGUF node, two reviewed wheels, three terms files and three models. The
  wheel license links follow the mirrored wheels. The old grouped catalog
  remains a test fixture. See [engine setup](docs/native-managed-engines.md)
  for disk estimates and reproducible catalog checks.
- Interactive Setup now offers ComfyUI alongside sd.cpp and BGE. Core remains
  the default. The review window cycles through all choices and clears consent
  between plans. BGE remains blocked. A completed sd.cpp installation can keep
  its selection while the user reviews a new catalog. Interrupted installations
  still require the original plan.
- Separate public network checks confirmed exact HEAD sizes and HTTP 206 with
  explicit first and last bytes plus If-Range on all 16 URLs. Earlier requests
  sometimes returned 200 instead, including an open-ended resume for ComfyUI
  portable. Amika now sends the final byte explicitly and preserves a partial
  file if a server ignores the requested range. All 16 local SHA-256 values
  matched. Full remote SHA-256 matched for the seven objects under 1 MB.
  The nine larger remote objects were sampled only.

### Verification

- Pytest covered 252 modules in 21 batches under `.local/r2-20261228/`.
  The first run had two BGE worker timeouts and a vision commentary fixture
  failure. Those groups passed on rerun. With the latest affected groups,
  **9,240 passed, 7 skipped, 0 failed**. The skips require Windows symlink
  privileges. Ten batches reported a pytest cache write warning. See
  `qa-final/test-batches.json`. Ruff passed for src, scripts, tests and packaging.
- The PyInstaller prototype passed `scripts/check_bundle.py` and the strict
  LGPL `scripts/audit_codecs.py` check using the staged codec candidate.
  All 242 frozen Amika modules, the entrypoint and bundled catalog matched
  source. Source and frozen `--engine-probe` reports matched on all 44 checks.
  Frozen `--setup-doctor` correctly reported insufficient space on the test
  volume and missing BGE components.
- Offscreen frozen `--install-components --smoke-test` checks covered ComfyUI,
  multiple choices, dismissal and invalid input. With a Windows-only PATH,
  the engine probe and separate ComfyUI, Vulkan, CUDA 12 and BGE handoffs
  passed. Setup opened without creating a managed engine store or downloading
  models. Reports are under `.local/r2-20261228/qa-final/`.
- The final executable at `.local/r2-20261228/final/dist/Amika/Amika.exe`
  is 9,829,040 bytes with SHA-256
  `3339fffbe96d421dde916809a745436bc99d0afbf3ce228553c79ec593b0fd85`.
  Inno Setup compiled `.local/r2-20261228/final/Amika-R2-Prototype.exe`
  (77,949,488 bytes) with SHA-256
  `93a220e1358699601db1670284b89ba215a6971db99200513905e8c85ed0ca5d`.

### Remaining checks

- Exercise the installer on clean Windows, including the storage page, first
  run, upgrade and uninstall. Verify real R2 download, interruption, resume,
  installation, restart and GPU generation. The installer was compiled only.
- BGE needs an approved catalog and bootstrap. Distribution approval and
  release acceptance remain open.

<a id="prototype-0121"></a>

## 2026-12-28 — Settings and Component Setup (0.1.21 prototype)

- Updated Settings navigation, light and dark themes, and Local Engines cards.
  Each reviewed plan shows the storage destination and credits verified cached
  files. One checkbox accepts the listed licenses. A separate checkbox gives
  download consent. Changing the plan clears the approvals.
- Interactive Windows Setup now opens `--component-setup-only` before Finish
  for selected sd.cpp or ComfyUI components. Core-only and silent installs skip
  the handoff. BGE remains unavailable pending an approved catalog and bootstrap.
- [Component Setup](docs/native-managed-engines.md#installer-and-folder-selection)
  reports progress, speed and time remaining. Users can pause, resume, retry
  and verify files. The installer distinguishes installed (0),
  skipped (10), incomplete (11), failed (12) and invalid handoff (13).

### Verification

- The final isolated pytest run covered 252 modules in 21 batches.
  **9,253 passed, 7 skipped, 0 failed**. Ruff passed. Offscreen Qt checks found no
  layout issues across 89 cases at each of 100%, 125%, 150% and 200% scaling
  (356 checks). See `modern21b-batches.json` and the four `layout-*.json`
  reports under `.local/prototype-0.1.21/modern/qa/`.
- The prototype bundle and strict LGPL codec audits passed. All 246 frozen
  Amika modules matched source. Source and frozen `--engine-probe` (44 checks)
  and `--settings-probe` (33 checks) reports agreed. Isolated handoff tests
  covered single and multiple selections, invalid and missing requests, core
  startup and startup after Component Setup. No optional models were downloaded.
- Inno Setup produced
  `.local/prototype-0.1.21/modern/Amika Prototype Setup 0.1.21.exe`
  (77,998,036 bytes), SHA-256
  `9c73fd758320efa9295e5c4647a03bfd77ba008a2637fb3563561886d9b4a9ea`.
  The installed executable matched the 0.1.21 bundle during that check, with
  SHA-256 `71e258799d04b9d603f861feb34a92813abadea639966c9fa924cefd1284808b`.

<a id="prototype-0122"></a>

## 2026-12-29 — Chat taskbar icon and tray recovery (0.1.22 prototype)

- Chat now opens as a top-level window with its own icon. Setup still manages
  application exit. The Windows application ID matches the installer shortcuts
  for each build. PyInstaller uses a windowed launcher and initializes missing
  output streams before multiprocessing starts.
- Fixed repeated `QAction already deleted` errors during Chat polling. The tray
  owns the avatar menu and actions, recreates deleted actions and removes its
  event filter during shutdown. Clearing the menu reproduced the failure in
  tests. The original desktop trigger remains unknown.
- Frozen GUI exceptions write the version, timestamp, exception type and Amika
  module locations to `logs/crash.jsonl` under the selected data directory.
  Messages, paths and local variables are excluded. Duplicate records are
  suppressed for 30 seconds. Rotation keeps one previous file at 64 KiB.

### Verification

- `.venv/Scripts/python.exe -B .local/prototype-0.1.22/qa/suite.py desktop22`
  ran all 253 pytest modules in 22 isolated batches.
  **9,261 passed, 7 skipped, 0 failed**. See
  `.local/prototype-0.1.22/qa/desktop22-batches.json`.
  `ruff check src scripts tests packaging` passed.
- `scripts/check_bundle.py` and the strict LGPL `scripts/audit_codecs.py`
  audit passed. All 248 frozen Amika modules, the entrypoint and the bundled
  engine catalog matched source. The scan found no private models. The packaged
  `Amika.exe` is an x64 Windows GUI executable (PE subsystem 2).
- All 16 checks in `.local/prototype-0.1.22/qa/check_package.py` passed with
  isolated data and offscreen Qt. Source and frozen reports matched for all
  44 engine and 33 Settings checks. The frozen app passed six component handoff
  cases, core startup, startup after Component Setup and direct Chat startup.
  Chat shut down its workers and no crash log appeared. See
  `.local/prototype-0.1.22/qa/packaged-j4qh8q_n/checks.json`.
- A separate native Windows run of the packaged `--chat --smoke-test 3500`
  with an empty profile found a visible, activatable top-level window with an
  icon, no owner and no tool-window flag. Chat stopped its workers and exited
  with code 0. See the window properties in
  `.local/prototype-0.1.22/qa/native-chat-dbq5z4a3/native-checks.json`.
- Inno Setup produced `.local/prototype-0.1.22/Amika Prototype Setup 0.1.22.exe`
  (78,001,032 bytes), SHA-256
  `79228cedaf29a7a61652da51761f4853a3731ba0579c46b843be513c75290dae`.
  The packaged `Amika.exe` SHA-256 is
  `d98a8fbee39b85640a78b11a6d36ee69c2003ab200a1e3587318e30f9aaecfdc`.
  Both hashes match `.local/prototype-0.1.22/result.json`. The desktop update
  is left to the user.

### Remaining checks

- After manual upgrade, launch Chat from the shortcut, confirm the Amika icon
  appears on the Windows taskbar without a terminal, then hide, restore and
  exit through the tray. Verify that repeated menu use produces no tray errors.
- Exercise a real optional download, interruption, resume, installation and
  restart. Verify GPU generation and physical audio separately. BGE approval,
  feature parity, distribution approval and a clean Windows install, setup,
  launch, upgrade and uninstall without system Python, Node.js or Electron
  remain open.

<a id="prototype-0123"></a>

## 2026-12-29 — Built-in updater (0.1.23 and local 0.1.24 candidate)

- Installed Windows launches offer **Settings → Updates** and an English or
  Indonesian popup. Default checks start after 30 seconds and repeat every
  six hours. Automatic downloads are off by default. Dismissal snoozes the
  displayed release for 24 hours. **Restart & Update** is explicit.
- The worker authenticates Ed25519 metadata, resumes a signed full installer
  and checks its size and SHA-256. Local state is separate from settings.
  A network failure leaves a previously verified installer usable. A retry
  after interruption requires verification and a new restart decision.
- A pinned, independently frozen helper starts before the worker job. It
  requires an acknowledged request, clean shutdown, launcher exit and
  mutex release. The helper rechecks the registered target and signed bytes.
  GUI readiness for the expected version and process confirms the update.
- Setup now determines upgrade eligibility before processing component
  choices. Upgrades keep the registered location and skip component and
  model folder pages. Unfinished reviews remain in Local engines. The
  initial compiled fixture showed that selecting core alone could leave
  optional entries selected with `/TYPE=full`. The final installer excludes
  optional entries on upgrades, including explicit full and custom choices.
- The checkout stays at 0.1.23. `scripts/build_prototype.ps1 -CandidateVersion`
  builds a separate version-only test copy. The build audit now detects stale
  frozen modules. The early 0.1.23 package lacked the OpenSSL notice and had
  five stale modules. Use only the final outputs below.

### Final local artifacts

| File under `.local/` | Bytes | SHA-256 |
| --- | ---: | --- |
| `update23/final/Amika Prototype Setup 0.1.23.exe` | 86,675,927 | `ebfd4502edadc882015b920410bdedea30a69b641f27f70715fa1cc75804a5ba` |
| `update24/final/Amika Prototype Setup 0.1.24.exe` | 86,658,108 | `33acd603773dfbf70fb392a7b7d7f6469f09d2ffb849417715285620b2e4a6d7` |

The upload layout is `.local/update24/final/r2/updates/prototype/`. Only
the signed metadata, signature, versioned installer and changelog are there.
The prototype signing identity remains DPAPI-protected on the build account.
The earlier staging directory outside `final/` is superseded.

### Verification on the development host

- `.venv/Scripts/python.exe -B .local/update23/qa/suite.py final23` covered
  all 257 pytest modules across 22 isolated batches. **9,336 passed, 7 skipped,
  0 failed**. Skips require Windows symlink privileges. The earlier interrupted
  run had two avatar timeouts and a launcher fixture missing its readiness
  signal. Both avatar tests passed on rerun. The launcher fixture now uses the
  real controller with isolated registration and checks the two restart modes.
  `ruff check src scripts tests packaging` passed. See
  `.local/update23/qa/final23-batches.json`.
- A final combined pytest run of the updater, installer handoff, launcher
  and bundle notice tests passed all 140 cases. This overlaps the full suite.
  See `.local/prototype-0.1.23/qa/updater-final/result.log`.
- Both builds passed `scripts/check_bundle.py` and the strict LGPL codec
  audit. All 260 app modules, 14 helper modules, both entrypoints and the
  engine catalog matched the corresponding build inputs. No private model
  files were found. See `final/result.json` under each version's output.
- All 17 startup and component checks passed per build, including 44 engine
  and 33 Settings checks matching source and frozen reports. See
  `.local/update23/qa/packaged-m33omgj7/checks.json` and
  `.local/update24/qa/packaged-gx186k15/checks.json`.
- A compiled Inno probe passed eight cases with fixture registration. It
  stopped intentionally at preparation with exit 7 in each case. No files
  were installed. See `.local/update23/qa/wizard-uojlljao/checks.json`.
- `scripts/prepare_update.py verify --root .local/update24/final/r2` and
  `scripts/probe_update.py --root .local/update24/final/r2` passed. The
  simulated HTTP transfer interrupted at byte 131,072, reopened the isolated
  store, resumed with HTTP 206, verified the full corrected installer and
  validated the handoff. The probe aborted before installation.
- The 0.1.23 frozen helper accepted the signed candidate. The 0.1.24 helper
  refused an equal version. Modified signatures, manifests, truncated files
  and equal-size modified installers were rejected. Separate offscreen
  `--after-update` launches preserved seven synthetic profile files and did
  not trigger a download. All 20 checks passed in
  `.local/update24/final/pair-y7ueuegz/checks.json`.
- The Settings-to-popup test used a real Qt window, background worker and
  fixture helper. The Windows pipe test observed a pre-job child survive
  clean owner exit. All 96 offscreen popup layouts passed at 100%, 125%,
  150% and 200% scale with Windows Segoe UI fonts. See
  `.local/update24/final/popup-matrix-*.json`.

<a id="prototype-0124"></a>

## 2026-12-29 — Published 0.1.24 prototype test update

- `scripts/prepare_update.py verify --root .local/update24/final/r2` passed.
  The release host used `prepare_update.publish` with rclone and
  `--s3-no-check-bucket` at `amika-r2:amika-models/updates/prototype/`.
  It checked the installer and changelog before publishing the signature
  and [manifest](https://buckets.amika-is.me/updates/prototype/latest.json)
  in that order. All four R2 objects matched their local SHA-256 digests.
- The first upload omitted cache headers. Reapplying the same bytes with
  explicit upload headers corrected them. R2 readback and public HTTPS
  confirmed immutable caching for one year on the two versioned files and
  a 60-second lifetime with revalidation on both metadata files.
- The 0.1.23 Python updater used a fresh repository-local profile and real
  HTTPS requests. It authenticated the public offer, matched the signed
  metadata and changelog to staging, paused at 1,048,576 bytes, reopened
  the store and resumed with HTTP 206 through byte 86,658,107. The transfer
  reached `ready` with 86,658,108 bytes and the SHA-256 listed above.
  The packaged helpers ran `--verify-staged` offline against identical bytes.
  Version 0.1.23 accepted the offer and 0.1.24 rejected an equal version.
- The separate `v1/` inventory still matched all 16 catalog names and sizes
  totaling 24,385,024,629 bytes. See `.local/update24/qa/live-r2-uv74o08e/`
  for `publication.json`, corrected `headers-*.json`, `public-updater.json`,
  `frozen-audit.json` and `inventory.json`.

### Git history and release verification

The 24 commits after `v0.1.18` group existing work into feature changes and
six prototype milestones. The December 13–29 author dates (UTC+7) were
assigned retrospectively. Committer dates record when the commits were made.
The milestone notes above retain the original build and test evidence.

- The checkout now matches the published 0.1.24 version in the Python package,
  project metadata, and installer. This records the existing R2 build.
  The next-version test fixtures now follow the checkout version.
- Compared compiled Amika modules, entrypoints, and catalog bytes against the
  archived 0.1.19 through 0.1.24 builds. All six matched, including the 14
  helper modules and helper entrypoint for each of 0.1.23 and 0.1.24.
  Earlier installer and documentation revisions were reconstructed. Each
  installer script compiled with a placeholder payload. These checks do
  not establish reproducible installer binaries or a clean Windows upgrade.
- Focused pytest runs in isolated copies of the six release trees passed
  496 cases in total. All intermediate commits also passed focused checks.
  These overlap the full suite. The release preparation commit verified
  the staged signed package offline.
- `ruff check --no-cache src scripts tests packaging` passed. The complete
  offscreen pytest run covered 257 modules in 22 batches. The first batch
  exposed a fixed-version snooze assertion. After correcting the fixture,
  that batch passed all 277 cases. Final totals were **9,336 passed, 7 skipped,
  0 failed**. See `.local/history-dec29-zypi_4pd/` for `histFinal-batches.json`,
  `frozen-matrix.json`, `inno.json` and the per-step reports.

### Remaining acceptance

- The publication checks did not run Setup or change the installed app.
  From a registered Windows 0.1.23 installation, check the live notification
  and **Settings → Updates → Check for updates** or **Retry**. Select
  **Update**, then **Restart & Update**. Verify silent installation, relaunch
  into the saved companion, version 0.1.24, shortcuts, tray, focus and
  physical multi-monitor behavior.
- Stable signing and Authenticode publisher approval, physical device and
  optional-engine checks, feature parity, distribution approval and clean
  Windows installation, upgrade and uninstall remain open.
