# Amika Python Migration Context

> Synthesized from the latest substantive Codex session for `amika-python`:
> `~/.codex/sessions/2026/11/27/rollout-2026-11-27T10-13-57-01a21afe-d0e2-7880-bfee-33be86c3aabc.jsonl.zst`
> (active 2026-11-27 10:13 WIB - 2026-11-29 15:46 WIB), cross-checked with `STATUS.md`, `PRODUCT.md`, `docs/migration-plan.md`, `docs/acceptance.md`, and `CLAUDE.md`.
>
> *Note on newer Codex session files:* Four small `.jsonl` files on 2026-12-07 (`cwd=amika-python`) are short connectivity pings without assistant replies. The 2026-11-27/28/29 `01a21dc2-*` rollout pair (`cwd=amika-python`) worked on `../amika-website-promotional` / Amika Playground (`amika-is.me`), not `amika-python`.

## Repository State

- **Branch:** `codex/python-migration` (HEAD `7903ae5`, `docs(status): record the initial Git history`).
- **Working tree:** 80 modified/untracked files carrying verified milestone work from 2026-11-27 to 2026-11-29. Preserve all existing edits; do not reset or reinitialize Git.
- **Read-only references:** `../my waipu` and `<openamika-ref>` are strictly read-only behavioral references. Never run them, install dependencies there, or alter their files/Git state.
- **Conventions (`CLAUDE.md`):** Reply in terse English (`changed files + how to test`); write code, comments, commit messages, and docs in English. Keep development/test data isolated under `.local/`.

## Core Decisions & Constraints

- **Deliverable:** Native Windows desktop app (`Amika Setup.exe -> Penyiapan Amika -> Mulai Amika`) targeting Windows 10 build 19041+ and Windows 11 x64, with no system Python, Node.js, or Electron required.
- **Pure Python runtime + native UI:** Python 3.11 x64, PySide6/Qt Widgets, native Cubism Core/GL, background `asyncio` services, and immutable native commands/events (no app-owned HTTP/WebSocket server or webview). Optional AI engines (BGE, ComfyUI) stay in isolated environments and may retain local loopback APIs.
- **Witch-only scope:** Witch is the sole character in scope. Other models and the Hiyori candidate are retired. Witch assets stay external until provenance, hashes, notices, and redistribution approval are recorded in `assets/manifest.json`.
- **Security & data boundaries:** User data lives under `%LOCALAPPDATA%\Amika` (`AmikaPythonPrototype` in prototype builds); program files install under `%LOCALAPPDATA%\Programs\...`. Credentials use Windows DPAPI `CurrentUser` and stay isolated from settings, exports, logs, and status events.
- **Storage constraint:** Disk space on `D:` is tight; avoid new large model downloads or full managed ComfyUI installations unless explicitly requested. Existing local Qwen-Image models are reused via SHA-256 verification.
- **Explicitly deferred by user (skip until revisited):**
  - Microphone / speaker AEC follow-up (unmuted retest detected near-end voice with zero false triggers on quiet take; live interruption and speech clarity deferred).
  - Physical external USB webcam hotplug (no external webcam on host).
  - Clean-Windows VM install/upgrade/uninstall pass (no Windows VM available; host Windows 11 PC passed 31/31 installer lifecycle checks).
  - Full managed ComfyUI Setup installation on disk (deferred to save storage; existing local runtime + 3 Qwen models already verified GPU generation and PAP recovery).

## Architecture Overview (`src/amika/`)

- **`core/`** - Explicit data paths, lifecycle supervision, Windows Job Object lifetime protection (auto-terminates descendants on parent crash/exit), bounded worker/socket IPC.
- **`settings/`** - Schema v1 validation, atomic revision-safe persistence, DPAPI `CurrentUser` secret envelope, shared `FormWidget` backing both Setup wizard and Settings.
- **`avatar/` & `ui/avatar_proxy.py`** - Official Cubism Core/GL renderer isolated in `RendererProcess` child processes; `SnapshotLease` private staging with pinned Windows directory/file ancestry and trusted hashes; DPAPI `ImportJournal` recovery for interrupted folder/ZIP imports; load-time torso physics preprocessing (`0.35` weight); context-loss recovery and Windows power-broadcast handling; reply captions and mic-mute notices; per-monitor placement persistence, click-through, and drag/resize edit mode (`Ctrl+Alt+E`).
- **`conversation/`, `providers/`, `audio/`** - Surface/deep streaming, structured tone parsing, continuation dedup, reflection, proactive turns; OpenAI-compatible, Anthropic, Fish Audio, ElevenLabs, and local embedding adapters with strict first-byte/idle/total deadlines and cancellation; WASAPI PCM sink with stream-clock drain acknowledgment; PyAV audio decoding; Windows Voice Capture DMO bindings.
- **`vision/` & `ui/vision_monitor.py`** - Independent screen and webcam capture sessions; GDI capture exclusion for both Vision monitor and Witch; PyAV CPU-backed NV12-to-RGB conversion (resolves Qt `QGuiApplication` destructor hang after Integrated Camera capture); persisted Vision controls (screen region, interval, freshness, thresholds, JPEG quality capped at 1280x720) and persisted preferred camera fingerprint (explicit discovery only; capture always defaults off on restart).
- **`memory/` & `setup/engine_bge_*.py`** - Evidence-backed memory v2 (JSON + float32 vectors); managed BGE CPU embedding engine in a separate CPython environment (frozen `Amika.exe` never bootstraps `venv`/`pip`).
- **`pap/` & `setup/engine_comfyui.py`** - Foto/PAP planner, quotas, cooldowns, gallery verification/export, external & managed ComfyUI (`Python 3.13` + `UnetLoaderGGUF`) reusing 3 SHA-256-pinned Qwen-Image models (`5.22 GB` GGUF, `0.68 GB` VAE BF16, `9.35 GB` Qwen3-VL 8B INT8 ConvRot encoder), prompt cancellation, and restart recovery for interrupted jobs.
- **`desktop/`, `ui/tray.py`, `packaging/`, `scripts/`** - Bilingual tray menu (Settings, Vision monitor, Witch show/click-through/edit, Photos/PAP, opt-in Start with Windows, Exit); global shortcuts (`Ctrl+Alt+Shift+M`, `Ctrl+Alt+E`, `Ctrl+Alt+H`, etc.) with `shortcuts.json` and env overrides; PyInstaller directory bundle (`packaging/amika.spec`), Inno Setup installer (`packaging/amika.iss`) with data-preserving default uninstall + explicit Yes/No removal prompt and locked-file retry, and bundle/notice audit (`scripts/check_bundle.py`).

## Latest Progress (2026-11-27 to 2026-11-29)

- **Overall completion:** Last recalculated at **~88%** on 2026-11-27 (up from 85% baseline), with substantial Vision, installer, notices, and codec work completed afterward on Nov 28-29.
- **Completed in this session:**
  1. **Managed BGE CPU:** Scaled download deadlines and added transient network retry; packaged BGE CPU install (52 artifacts), separate-process reopen (~115 s, normalized 768-dim embedding), and binary upgrade preserving all 177 durable files all passed. Default catalog remains disabled until acceptance.
  2. **ComfyUI & PAP:** Verified 2.02 GB ComfyUI archive, Python 3.13 + `gguf` 0.19.0 / `protobuf` 7.36.2 pins, offline CPU startup (20.86 s, `UnetLoaderGGUF`), schema-4 local model reuse (dropping disk estimate 58.4 GB -> 27.9 GB), real RTX 5050 768x768 PNG generation (140 s using existing runtime + 3 local Qwen models), prompt cancellation, and restart recovery for both external and managed ComfyUI.
  3. **Witch import recovery & desktop UX:** Implemented DPAPI `ImportJournal` recovery for interrupted folder/ZIP imports; wired full tray menu (PAP, Settings, Vision monitor, Witch show/click-through/edit, Start with Windows, Exit); added per-monitor Witch placement, global shortcuts + `shortcuts.json`, edit mode, captions/mute notices; fixed Setup wizard standalone provider-editor overlap.
  4. **Physical device checks (single-display Windows 11 host):**
     - Verified GDI screen capture exclusion (Vision monitor + Witch excluded) and clean reopen/exit in both source and packaged builds.
     - Fixed Windows shutdown hang after Integrated Camera capture by converting CPU-backed NV12 frames via PyAV (`src/amika/vision/image.py`, `src/amika/vision/capture_worker.py`); verified real frames and exit code `0` in source and two packaged runs.
  5. **Prototype installer & notices:** Built `Amika Prototype Setup.exe` (~81 MB), removed dev-only Pytest/Pygments, bundled notices for 20 wheel distributions + CPython/PyInstaller/PyOpenGL, and passed **31/31** install, 0.0.9->0.1.0 upgrade, running-app block, and uninstall data-choice checks on the Windows 11 host.
  6. **Persisted Vision controls & preferred camera:** Wired screen region, timing, thresholds, JPEG quality, and preferred camera fingerprint into Setup/Settings (schema v1) and Vision monitor (`Choose camera` matches fingerprint without auto-starting capture). Verified with 869 + 91 focused tests and source probes (17/17 Vision, 33/33 Settings).
  7. **LGPL PyAV codec candidate (2026-11-29 15:46 WIB):** Rebuilt PyAV 16.1.0 (CPython 3.11 x64) against stock FFmpeg 8.0.1 shared libs (LGPLv2.1+, zero `x264`/`x265` DLLs, plus MSYS2 `winpthreads` + notice). Built candidate bundle at `.local/codec-candidate-bundle/dist/Amika/Amika.exe`; passed `scripts/check_bundle.py`, 145 focused tests, and 34 frozen Voice/Vision checks with byte-identical MP3/WAV/Opus/NV12 outputs.
  8. **Qt/FFmpeg/zlib notices, tracked codec audit, ported diagnostics & release-gate packaging (2026-12-07):**
     - Added verbatim Qt 6.12.0 LGPLv3/GPLv3, Qt FFmpeg 9.0.1 LGPLv2.1/`LICENSE.md`, zlib 1.3.1 `LICENSE`, and `CORRESPONDING_SOURCE.md` under `packaging/notices/`; enforced `STATIC_NOTICE_FILES` and `QT_FFMPEG_DLL_SHA256` in `scripts/check_bundle.py` and `packaging/amika.spec`.
     - Added tracked strict-LGPL DLL auditor (`scripts/audit_codecs.py`, `tests/test_audit_codecs.py`), counts-only privacy scanner (`scripts/check_privacy.py`, `tests/test_check_privacy.py`), and offline read-only setup doctor (`src/amika/setup/doctor.py`, `tests/test_setup_doctor.py`, `--setup-doctor` / `--verify-hashes`).
     - Added release-gated checks and packaging (`scripts/check_bundle.py --release`, `packaging/amika.iss` `#ifdef ReleaseBuild`, `scripts/build_prototype.ps1 -Release` + automatic `audit_codecs.py`, `uninstall_data.py` `prototype=False` + `--remove-user-data`).
     - Fixed `src/amika/setup/engine_probe.py` interruption boundary across `EngineDownloader` automatic retries; rebuilt LGPL `Amika.exe` (`d57962a5...`) and `Amika Prototype Setup.exe` (`a4c07195...`); passed live strict-LGPL codec audit, 4/4 frozen doctors, and **12/12 frozen fixture probes** (251/251 checks).
  9. **Green full test suite, zero-finding privacy pass & Clean-Windows VM test kit (2026-12-08):**
     - Fixed all remaining test failures (`test_avatar_production_probe.py`, `test_engine_bootstrap.py`, `test_engine_store.py`, `test_engine_bge_launch.py`); full 237-file suite (16 batches, `QT_QPA_PLATFORM=offscreen`) passed **8,837 passed, 7 skipped, 0 failed**; repo-wide `ruff` clean.
     - Redacted personal/local workstation paths from 7 docs and calibrated `scripts/check_privacy.py`: **554 files scanned, `failing_files: 0`**.
     - Verified frozen LGPL `--vision-probe` (17/17) and `--setup-doctor`, parameterized `AppVersion` in `packaging/amika.iss`, compiled Clean-Windows VM installer pair (`0.0.9` + `0.1.0`) under `.local/vm-test-kit/` with `SHA256SUMS.txt`, and documented the VM runbook in `docs/acceptance.md`.

## Remaining Work & Immediate Next Steps

1. **Immediate next step:** Run the Clean-Windows VM install/upgrade/uninstall runbook in `docs/acceptance.md` using `.local/vm-test-kit/Amika Prototype Setup 0.0.9.exe` and `0.1.0.exe`.
2. **Release bundle & approvals (`docs/acceptance.md`):**
   - Record Witch provenance, hashes, Cubism notices, and explicit redistribution approval in `assets/manifest.json`.
   - Build production `Amika Setup.exe` via `scripts/build_prototype.ps1 -CodecCandidate .local/codec-replacement-20261129/candidate -Installer -Release`.
3. **Optional local engines:**
   - Enable default BGE catalog once accepted.
   - Run full managed ComfyUI Setup install/reopen when sufficient disk space is available (currently deferred).
4. **Remaining verification:**
   - Packaged and physical verification for the newly persisted Vision controls and preferred camera selection.
   - Witch visual/animation parity comparison against the reference, mixed-DPI displays, real GPU driver reset, and physical sleep/resume.
   - Deferred gates (when hardware/VM available): physical mic/speaker AEC follow-up, external USB webcam hotplug, and clean-Windows install/upgrade/uninstall pass.
