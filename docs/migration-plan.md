# Amika: complete Windows Python migration

Current character scope is Witch only. The user retired other character models;
the former multi-character acceptance and alternate bundled-avatar candidate are
superseded. Witch assets still require provenance, hashes, notices and explicit
redistribution approval before entering a release bundle.

## Target and architecture

Deliver one native Windows application: **`Amika Setup.exe` → Penyiapan Amika → Mulai Amika**. Preserve the companion’s current behavior across conversation, animation, voice, vision, memory, PAP, settings, and local-engine setup.

- **Core:** Python 3.11 x64, PySide6 Qt Widgets, native Cubism rendering.
- **Services:** background `asyncio` loop; `httpx`, `websockets`, and MessagePack for providers.
- **Audio:** QtMultimedia playback, PyAV decoding, NumPy analysis. Windows Voice Capture DMO provides microphone echo cancellation, noise suppression, and gain control through Python COM bindings.
- **Packaging:** PyInstaller directory bundle, wrapped by Inno Setup into one downloadable installer.
- **Structure:** add the Python package under `amika/` in this repository. Keep the existing implementation as a reference during migration; archive it in Git after parity is accepted.
- **Windows only:** native windows replace the browser interface, Electron shell, and monitor bridge. The finished application has no application-owned web server or Node.js runtime. Optional AI engines retain their necessary local APIs.

## Interfaces and data

- Native controls call validated Python services through immutable commands and events. Preserve turn, speech, segment, reply-part, job, model-session, capture-session, and mute-revision identities.
- Keep Qt objects on the GUI thread. Bound worker queues, replace superseded preview frames, and preserve ordered speech/control events. Reject stale results when they reach the GUI or playback.
- Preserve provider slots, inheritance, capabilities, request snapshots, deadlines, cancellation, retry restrictions, and credential-origin binding.
- Store application data under `%LOCALAPPDATA%\Amika`; install program files separately under `%LOCALAPPDATA%\Programs\Amika`.
- Retain settings schema version 1, the DPAPI credential envelope, memory version 2 JSON and little-endian float32 vectors, image counters, and setup receipts. Import existing data only through an explicit, backed-up operation.
- Reuse model assets, animation banks, SVG effects, translations, workflows, and portable configuration as data. Package assets through an approved manifest.

## Implementation order

1. **Record the migration baseline.**  
   Create a parity checklist mapping every authored module to its Python replacement, reusable data, or retired platform infrastructure. Use current code and pending edits as the behavior reference. Record historical ComfyUI test failures separately. Update the [migration document](<C:/Users/Lenovo/Desktop/All Projects/my waipu/docs/windowsPythonMigration.md>) as milestones pass.

2. **Prove native rendering and audio first.**  
   Evaluate `live2d-py` against the actual required parameter, drawable, expression, motion, physics, matrix, and framebuffer hooks. Test the explicitly selected Witch model in a transparent Qt overlay, including clipping, alpha, staged reload/recovery, DPI, capture exclusion, and packaged startup. A binding that cannot preserve the evaluation order blocks the renderer port until suitable binding support is obtained.  
   Prototype Voice Capture DMO with Qt playback on real speakers and microphones. Verify echo rejection, intelligible proactive interruption, mute, device switching, and packaged operation. Explicit PTT remains available after audio failures; fallback operation alone does not pass this milestone. Pin dependencies after these prototypes succeed.

3. **Build the service foundation.**  
   Implement paths, configuration validation, atomic persistence, locks, DPAPI, provider adapters, safe errors, and lifecycle supervision. Preserve OpenAI-compatible, Anthropic, Fish Audio, ElevenLabs, and local embedding contracts. Startup reports readiness; shutdown cancels work and stops only application-owned processes.

4. **Port conversation and speech.**  
   Preserve surface/deep streamed bubbles, structured tone parsing, continuation deduplication, private reflection, and proactive conversation. Keep the current 30-second quiet delay, two successfully played unanswered-turn limit, VAD behavior, and sentence pauses.  
   Decode and schedule speech through one playback clock shared with animation. Completion requires actual playback drain and the final pause. Typing, PTT, permitted voice interruption, mute, cancellation, and device failures must invalidate late work.

5. **Port animation, desktop controls, and vision.**  
   Preserve authored pose composition, expression catalogues, animation banks, speech gains, physics weighting, missing-parameter fallbacks, framing, and model-specific wing controls.  
   Implement tray controls, shortcuts and fallbacks, click-through/edit modes, saved monitor bounds, captions, and optional Windows startup.  
   Replace the monitor with a native window. Preserve independent screen/webcam sessions, scene signatures, freshness, newest-frame scheduling, routing, explicit fresh inspections, and relevant commentary. Closing the last monitor stops continuous sampling and clears visual context; explicit inspections use temporary capture ownership.

6. **Port memory, PAP, and managed installation.**  
   Preserve acknowledged-speech evidence, literal quotations, corrections, shared keyword/vector retrieval, durable jobs, deletion fencing, and explicit rebuild/retry. Reuse the existing Python BGE service.  
   Preserve PAP planning, current character configuration, provider selection, synchronous reservations, quotas, cooldown, cancellation ownership, progress, ETA, and validated image publication. Retain external/managed ComfyUI, sd.cpp, and explicit Cloudflare selection with no automatic paid fallback.  
   Port reviewed installation plans, license acceptance, hardware checks, verified resumable downloads, safe extraction, receipts, interrupted-job recovery, and process cleanup. Supply BGE with a separate managed CPython environment: frozen `Amika.exe` cannot bootstrap `venv` or `pip`.

7. **Complete the native setup and settings GUI.**  
   Persist **language → avatar → required Chat → optional voice/hearing/vision/PAP/memory → privacy → start** across application restarts. Preserve explicit save/cancel, independent form drafts, advanced settings, provider tests, diagnostics, and translated labels.  
   Include Witch as the licensed default character after verifying redistribution terms, pinned provenance, hashes, and notices. Until approved, require an explicit external Witch selection. Support validated Witch folder/ZIP imports in setup and Settings; failed imports leave the active model intact. Missing approval blocks release. PAP references remain separately configured.

8. **Produce and accept the Windows release.**  
   Bundle the interpreter, Qt, codecs, native dependencies, approved avatar, and notices. Exclude developer configuration, credentials, personal data, and unapproved assets. Preserve user data during installer upgrades; uninstall removes it only through a separate explicit choice.  
   Port useful diagnostic commands to Python. After acceptance, replace active JavaScript build/runtime instructions and archive the old implementation.

## Validation and completion

Use `pytest`, deterministic clocks, temporary storage, fake providers, and synthetic models for meaningful regression tests:

- Provider streaming, deadlines, partial-output retry restrictions, secret isolation, and settings conflicts.
- Speech interruption, final-pause acknowledgment, stale callbacks, proactive readiness, and surface/deep failure handling.
- Vision freshness, source changes, unchanged frames, monitor closure, and explicit inspections.
- Memory evidence, corrupt-vector recovery, deletion during extraction, and embedding fallback.
- PAP concurrent admission, queue zero, restart quotas, uncertain submission, ready/cancel races, and owned-process cleanup.
- Downloads, interrupted installation, archive/path escapes, model imports, and data migration.

Keep animation quality and native device behavior as physical checks rather than recreating removed secondary test suites.

Acceptance requires clean Windows testing without Python, Node.js, or development tools: installation, resumed setup, chat, voice, speaker echo cancellation, avatar rendering, monitor capture exclusion, optional-engine installation, upgrade, shutdown, and uninstall. Test DPI changes, multiple monitors, device unplug/replug, and suspend/resume.

## Locked defaults

- Windows 10 build 19041+ and Windows 11, x64.
- Witch is the only character; an approved bundled Witch and validated external Witch imports are the release targets.
- Cloud configuration works without local AI downloads; optional features install through the GUI.
- Current source behavior takes precedence over stale documentation.
- Subagents are used for this review only; no reusable agent configuration files.
- Planning only: no files changed, dependencies installed, or installer built.

