# Amika Python

Native Windows migration of Amika, focused on the Witch Live2D character. This repository contains native chat, voice, vision, evidence-backed memory, Foto/PAP and animation work plus the service foundation. Witch is the only supported character; other character models are retired. Full feature parity, device verification and release acceptance remain unfinished. The original `../my waipu` project stays read-only.

Read [product scope](PRODUCT.md), [current evidence](STATUS.md), [accepted chat plan](docs/migration-plan.md), and the [module parity inventory](docs/parity.csv).

## Development

Use CPython 3.11 x64. Keep the environment, caches, temporary files, and test data in this repository:

```powershell
New-Item -ItemType Directory -Force .local/tmp | Out-Null
$env:UV_CACHE_DIR = Join-Path (Get-Location) '.local/uv-cache'
$env:TEMP = Join-Path (Get-Location) '.local/tmp'
$env:TMP = $env:TEMP
uv venv --python 3.11 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements-prototype.lock
uv pip install --python .venv/Scripts/python.exe --no-deps -e .
.venv/Scripts/python.exe -m amika --data-dir .local/data
```

Native setup saves language, explicitly selected Witch assets, required chat, optional Voice/Hearing/Vision/Foto/PAP/Memory preferences and Privacy checkpoints. **Settings** in chat or setup edits independent drafts with **Save this form**, **Discard this draft** and **Reload this form**; revision conflicts preserve other dirty forms. The Providers tab exposes profiles, inherited slots, models, parameters, timeouts and origin-bound credentials. Provider tests are explicit and do not save drafts. All storage/provider work runs off Qt's thread. Avatar editing remains in Setup. See [native settings](docs/native-settings.md).

After setup, choose **Start chat**, or run `python -m amika --chat --data-dir .local/data` through the repository environment to explicitly load saved settings on a worker. Directly constructed chats remain inert until given a selected snapshot or explicit loader call. Fresh optional preferences default off; saved enabled preferences restore their controls after old work has stopped. Send streams a short Amika reaction and, when needed, a deeper continuation in separate bubbles, with repeated openings removed and bounded sentence/tone metadata. Enable **Voice** to use the configured TTS slot and native playback. Text keeps streaming during playback, and mute cancels current voice while preserving text. Stop cancels both stages, and New chat clears its in-memory context. See [typed chat](docs/native-chat.md) and [native voice](docs/native-voice.md).

For explicit voice input, enable **Microphone**, then press and hold **Hold to talk**. Release ends capture and sends an admitted transcript through the same staged chat pipeline. Microphone defaults off; opening chat or enabling it alone starts no capture or provider request. Capture lasts at most 30 seconds and transcription waits for native capture cleanup. Typing, Stop, microphone disable and closing chat cancel pending input. PTT can cancel an automatic reply, then waits for its playback cleanup before recording. See [native input](docs/native-input.md) for setup, filters and verification boundaries.

Enable both **Microphone** and **Hands-free** to detect speech without holding the button. Hands-free defaults off and uses bounded native listening epochs. Detected speech waits for capture cleanup before the saved STT slot sends it through normal chat. Idle listening permits automatic conversation; sustained louder input can interrupt actual automatic voice when the DMO AEC configuration is present. PTT pauses the listener before recording. See [native hearing](docs/native-hearing.md) for thresholds, shared ownership and physical verification limits.

**Automatic conversation** also defaults off. Enable it together with **Voice** to allow private reflection and automatic follow-ups through the saved reflection, chat and TTS slots. Idle decisions wait 30 seconds; requested reflection waits for the owning reply's actual playback, final pause and cleanup. Only successfully played automatic turns count toward the limit of two unanswered turns. Private hints and plans stay out of bubbles and history, and typing cancels automatic work across shared chats. See [native reflection](docs/native-reflection.md) for ownership, cleanup and verification boundaries.

Open **Vision monitor** from chat, then select a screen region or explicitly choose a camera. Both continuous sources default off. Screen and webcam use independent native owners and the saved vision slot; unchanged images avoid repeated inference and observations expire after five seconds. Closing the last monitor cancels sampling and clears context. **Inspect now** uses a new temporary capture and waits for cleanup before description. See [native vision](docs/native-vision.md). Chat requests route named or ambiguous visual intent and attach fresh, source-bound inspections to both reply stages; unavailable sources never use cached substitutes. See [native chat vision](docs/native-chat-vision.md).

Private reflection now accepts current/recent visual observations as untrusted context. Source changes, last-monitor closure, typing and expiry invalidate pending visual decisions and their private guidance. **Visual commentary** defaults off and independently requires **Voice**. The saved `visionFilter` slot must admit a relevant moment tied to the current conversation; no conversation or unrelated scenes produce no speech. An admitted comment uses native TTS and adds only an assistant entry after consumed audio, final pause and owned cleanup. It adds no synthetic user message or assumed memory evidence. See [visual reflection and commentary](docs/native-vision-commentary.md) for controls, cancellation and deterministic verification.

**Memory** also starts off. Enable it to open memory only in the selected application-data directory, then choose **Manage memory** to review originals, facts and jobs. Only fully synthesized speech with consumed PCM, final pauses and confirmed playback cleanup can archive the original user input and spoken sentences. Text-only replies create no archive; proactive and visual speech retain assistant-only attribution. Typed chat recalls one source-bound evidence bundle for both reply stages. The saved `memoryWriter` slot validates literal quotations, and optional `memoryEmbedding` adds semantic recall with keyword fallback. **Preview forgetting** or **Preview clear memory** shows the exact revision and affected records before **Forget reviewed items**; forgetting retires old playback, query and job generations. The dialog also exposes due-job processing, explicit failed-job retry, vector rebuild and selected legacy JSON import with an exact backup. See [native memory](docs/native-memory.md) and the [audited memory contracts](docs/native-memory-plan.md). Current fixture/build evidence belongs in [STATUS.md](STATUS.md).

**Photos / PAP** defaults off. Settings now saves its explicit card/reference/workflow/mapping selection, provider, preset, quotas and origin-bound Cloudflare credential. Enabled saved choices are prepared on workers; generation still requires a photo request. The photo dialog also supports a session selection through **Apply selection**. Native jobs enforce reservations, quota, cooldown, cancellation and cleanup; admitted images appear in a native preview with a bounded caption. Local auto never chooses Cloudflare. Cloudflare requires explicit selection; managed ComfyUI and sd.cpp remain unavailable. Uncertain restart recovery has no confirmation shortcut. See [native Foto/PAP](docs/native-pap.md).

Credentials use DPAPI CurrentUser and stay out of portable settings. Existing installations are not imported automatically and selected avatars are not bundled. Saved screen/camera permissions fence direct and continuous capture; revocation cancels old source work and erases temporary observations. Complete managed hearing/BGE/image installation and recovery, avatar editing in Settings, photo reconciliation, remaining advanced/device behavior and clean Windows release acceptance remain migration work. Deterministic provider/playback/memory/image/settings fixtures do not establish physical microphone, AEC, screen/camera capture, real image generation, device or release acceptance.

## Checks

```powershell
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe -m ruff check src tests scripts
.venv/Scripts/python.exe -m amika --doctor
.venv/Scripts/python.exe -m amika --audio-doctor
.venv/Scripts/python.exe -m amika --audio-playback-probe --report .local/wasapi-source.json
.venv/Scripts/python.exe -m amika --vision-commentary-probe --data-dir .local/vision-commentary-source-new --report .local/vision-commentary-source-new/report.json
.venv/Scripts/python.exe -m amika --pap-probe --data-dir .local/pap-source-new --report .local/pap-source-new/report.json
.venv/Scripts/python.exe -m amika --settings-probe --data-dir .local/settings-source-new --report .local/settings-source-new/report.json
.venv/Scripts/python.exe -m pytest tests/test_settings_forms.py tests/test_settings_runtime.py tests/test_settings_form_widgets.py tests/test_settings_wizard.py tests/test_setup_progress_extended.py tests/test_chat_preferences.py tests/test_settings_probe.py tests/test_settings_probe_cli.py -q -p no:cacheprovider --basetemp=.local/pytest-settings-new
.venv/Scripts/python.exe -m pytest tests/test_pap_config.py tests/test_pap_contracts.py tests/test_pap_intent.py tests/test_pap_planner.py tests/test_pap_workflow.py tests/test_pap_providers.py tests/test_pap_storage.py tests/test_pap_jobs.py tests/test_pap_job_recovery.py tests/test_pap_runtime.py tests/test_pap_gui.py tests/test_pap_probe.py -q -p no:cacheprovider --basetemp=.local/pytest-pap-new
.venv/Scripts/python.exe scripts/probe_audio.py --silent-playback --json
.venv/Scripts/python.exe -m amika --avatar-lifecycle-probe --avatar '<selected Witch.model3.json>' --data-dir .local/native-audit/lifecycle-new --report .local/native-audit/lifecycle-new.json
.venv/Scripts/python.exe scripts/migration_inventory.py --reference '../my waipu' --verify
```

Default audio diagnostics do not capture the microphone. Explicit physical AEC recording options and their limits are described in [native audio](docs/native-audio.md). Selected source models stay read-only; temporary private copies support native loading. See [native rendering](docs/native-rendering.md) and the [original-code audit](docs/reference-native-contracts.md).

The playback probe emits only 300 ms of silence and verifies the same WASAPI
stream's clock, final padding, and worker cleanup. It does not test acoustic
echo cancellation. The avatar probe supports repeated `--switch-model` options
for explicit Witch selection and isolated-renderer replacement checks.

Setup's Test Avatar, `--avatar`, and the probe use asynchronous validation,
headless native preflight, private asset snapshots, and isolated candidate renderer
children. A successful new-frame activation acknowledgment precedes retirement of
the active avatar. Use `--data-dir` inside the repository for development and
frozen checks. Asset work and cleanup use owned processes with bounded IPC and
explicit retry. Job Object protection stops children on abrupt parent exit;
authenticated recovery preserves live and untrusted cache data. Source/frozen
crash matrices pass. Context teardown permits one bounded recreation per explicit
selection after clean old-child close proof. Native suspend/resume broadcasts
fence preparation and rebuild from fresh staging while preserving geometry.
Historical source and frozen Witch/IceGirl controlled Qt teardown and injected power cycles passed;
actual driver reset and physical system sleep remain unverified. Full imports,
animation/controller parity, and physical AEC remain gates, as recorded in
[native rendering](docs/native-rendering.md).

Display diagnostics now measure anonymous monitor geometry, actual avatar
framebuffer dimensions, and GDI capture exclusion over an owned opaque background.
No desktop pixels are saved. The optional observer listens for screen and power
events without initiating system changes. See [native display checks](docs/native-display.md).
`--cubism-audit` records the existing binding's public API and explicit parity
blockers without opening a model. A separate official Core bridge now has **39
header-reviewed APIs**, and the new standalone Python Qt/OpenGL renderer has
historically verified source/frozen Witch/IceGirl frames, clipping, transparency and cleanup. Current checks focus on Witch. It uses
explicitly selected official Core/shader files. Full animation/controller parity
remains open. Setup and normal avatar startup now support explicit Core selection. See
[Core SDK evidence](docs/native-core-sdk.md) and [renderer checks](docs/native-opengl.md)
for scope and the reproducible rendering command.

The explicit renderer probe also accepts `--animate` for selected motion,
expression, physics and authored speech/idle/body/blink/breath/mouth controllers.
It preserves idle-only saved parameters and one Core evaluation per diagnostic
timestamp. Scripted cues do not establish device playback coupling; banks require
explicitly admitted data. Setup offers renderer/artifact/bank/framing preferences,
saved through owned workers. See [production integration](docs/native-production.md)
and [native animation checks](docs/native-animation.md) for commands,
compatibility profiles and remaining acceptance work.

The Core route coalesces queued Qt frames, uses admitted detached geometry
buffers, and reports unique rendered FPS without counting framebuffer repaints.
Serial Witch performance and source/frozen evidence are recorded in [STATUS.md](STATUS.md).

```powershell
.venv/Scripts/python.exe -m amika --display-doctor
.venv/Scripts/python.exe -m amika --cubism-audit
.venv/Scripts/python.exe -m amika --avatar-display-probe --avatar '<selected Witch.model3.json>' --data-dir .local/display-check --report .local/display-check.json
```

## Prototype bundle

```powershell
./scripts/build_prototype.ps1
.venv/Scripts/python.exe scripts/check_bundle.py dist/Amika
./dist/Amika/Amika.exe --data-dir .local/bundle-smoke --smoke-test 1500 --report .local/bundle-smoke.json
./dist/Amika/Amika.exe --audio-playback-probe --report .local/wasapi-frozen.json
./dist/Amika/Amika.exe --pap-probe --data-dir .local/pap-frozen-new --report .local/pap-frozen-new/report.json
./dist/Amika/Amika.exe --settings-probe --data-dir .local/settings-frozen-new --report .local/settings-frozen-new/report.json
```

The directory bundle contains its Python interpreter and native libraries. Keep its files together. `packaging/amika.iss` is prototype Inno Setup compiler input; `./scripts/build_prototype.ps1 -Installer` additionally requires an available `ISCC.exe`. No production installer or clean-machine acceptance is claimed. The release asset manifest is deliberately unapproved until avatar/SDK provenance and notices are complete.

The build isolates its DLL search PATH from editor tools and verifies the output.
The audit rejects an incompatible ICU DLL shadowing Windows ICU and missing
Cubism shader resources. The existing avatar path's SDK shaders are collected
from the pinned dependency. The official Core DLL and selected avatar assets
stay external. The diagnostic requires an explicitly selected Standard shader
directory in repository `.local`; its seven sources match the existing bundled
wheel FrameworkShaders. No additional SDK copy is collected.

## Project helpers

The explicitly invoked creation skills produced focused [native migration](.cursor/agents/native-migration-auditor.md), [process ownership](.cursor/agents/native-process-reviewer.md), [avatar loading](.cursor/agents/avatar-loading-engineer.md), and [Cubism API](.cursor/agents/cubism-api-researcher.md) prompts plus a [migration checks skill](.cursor/skills/python-migration-checks/SKILL.md). They are project prompt files; their presence alone does not register them with Codex. Running subagents receive the relevant instructions explicitly.
