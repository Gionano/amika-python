# Native and release acceptance remaining

The deterministic suite and native API probes are development evidence. Complete these checks before accepting the corresponding migration milestones.

Current character acceptance covers Witch only. Other character models have
been retired; dual-model results below are historical evidence and do not create
an ongoing support requirement.

## Renderer gate

1. Resolve independent overlapping idle/action managers, visible drawable opacity/dynamic flags, and separate Core evaluation hooks. Preserve SDK drawing order; its getter absence alone is not an authored-port blocker. Reference load-time torso physics-weight preprocessing now has deterministic and native host evidence; full controller comparison remains required. See `reference-native-contracts.md` for original-source references.
2. Compare Witch motion/expression/lip/body composition, missing-parameter behavior, interruption fades, visible bounds, wing controls and comic placement with the reference at the same playback times.
3. Inspect all applicable clipping/blend modes on target GPUs. Test transparent overlay drag, click-through/edit modes, mixed-DPI monitors, scaling changes, Witch reload/recovery, actual driver reset, physical suspend/resume, and packaged startup across target Windows/device configurations.
4. Complete actual capture exclusion across the supported capture backends and target Windows/GPU configurations. The owned-crop GDI diagnostic below has source-host evidence; Windows Graphics Capture, Desktop Duplication and other required paths remain unaccepted. `SetWindowDisplayAffinity` readback alone is insufficient.

Historical same-process switching and current isolated renderer checks are
recorded separately in `native-rendering.md`. Setup/startup now stage bounded
private asset snapshots, repeat headless parameter-catalogue verification, and
start final Qt/SDK loading in a candidate child. A new-frame activation acknowledgment
precedes retirement of the active child. Windows read/ancestry pins and trusted
hashes protect staged assets through SDK disposal. Snapshot bytes are captured
during staging, rather than at initial source-path validation. Cleanup failures
remain visible, including retired-child failures. All 12 source/frozen abrupt
parent-crash stage/method checks passed, including child termination, dead-owner
recovery and live/untrusted-data preservation. Eight normal replacements also
passed with fresh isolated GL contexts. Context teardown now has detection and
one bounded recovery per explicit selection, gated on clean native close proof.
Generation fencing prevents stale activation and recreation during selection,
suspend or close. Windows power broadcasts trigger nonblocking retirement and
fresh staged reconstruction on resume.

Historical source and rebuilt frozen Witch and IceGirl checks each passed two actual Qt
context-teardown cycles and two injected power-transition cycles, preserving
geometry and recording clean window/SDK/pin shutdown. Frozen checks restricted
PATH to Windows directories and removed Python environment variables. Three
source and three frozen startup/render/shutdown runs also passed. Frozen setup
and silent WASAPI drain/clock/worker checks passed; physical AEC remains false.
These checks retain `driver_reset_verified: false` and
`physical_suspend_resume_verified: false`. Actual driver loss, system sleep,
full feature lifecycle and complete folder/ZIP import publication remain open.
Commands and latest source/frozen evidence are in `native-rendering.md` and
`STATUS.md`.

The native display diagnostic now samples only an owned opaque background crop
in the isolated renderer. Physical client coordinates come from native window
APIs, with a 512-by-768-pixel crop cap. A passing GDI `BitBlt`/`CAPTUREBLT`
comparison requires the background-only baseline, visible unprotected avatar,
then background restoration with capture exclusion, plus matching framebuffer
dimensions, restored affinity/geometry/opacity and confirmed cleanup. Source
and rebuilt frozen Witch and IceGirl checks historically passed: each had 260,400
background-only and excluded pixels over 260,400 total, with a visibly different
unprotected avatar crop, framebuffer 420 by 620 at DPR 1.0, restored
affinity/geometry and stopped workers. No desktop images were saved or native
cleanup errors recorded. Exact counts and report paths are in `native-display.md`.
This scoped result does not accept other capture backends or the vision service.
Frozen checks used Windows-only PATH with Python environment variables removed;
prototype build and bundle inspection also passed. These remain development-host
checks, with clean-Windows release acceptance still required.

`--display-doctor` reads anonymous monitor metadata without capture.
`--avatar-display-probe` supports selected monitor checks and an optional
0-through-300-second passive screen/power observer. It never initiates Windows
sleep, GPU reset or monitor reconfiguration. User-performed transitions can
produce native event/recovery evidence while physical acceptance flags remain
false. The host has one DPR-1 monitor; cross-monitor visual/DPI behavior remains
unverified. Commands and evidence limits are in `native-display.md`.

## Audio gate

1. Use explicit physical probes with chosen far-end speech, microphone consent, and repository output paths. Compare far-end-only capture against near-end speech to measure echo rejection and intelligibility.
2. Exercise typing/PTT/allowed voice interruption, microphone mute, partial playback, final silence/drain, stale callbacks, device switching/unplug/replug, and suspend/resume.
3. Verify packaged capture with real devices. PTT fallback and a configured DMO are useful but do not pass speaker AEC acceptance.

The current continuation prepares the physical test only. Microphone recording,
far-end/near-end intelligibility, echo rejection, and device behavior remain
unaccepted; controlled renderer/power checks do not supply audio evidence.

## Service and feature parity

Finish the provider contract scenarios and settings/schema/import review, then port surface/deep conversation, tone parsing, proactive conversation, animation, vision presence/freshness, acknowledged-evidence memory, PAP admission/jobs/quotas, safe resumable downloads, and managed-engine ownership. `docs/parity.csv` lists planned destinations, not accepted ports.

## Windows release

Approve and pin Witch provenance, asset hashes and redistribution terms, together with all SDK/Qt/codec notices. The default release character is Witch; private local assets remain excluded until this approval is recorded in `assets/manifest.json`. Build the production directory bundle and `Amika Setup.exe`. On a clean Windows 10 19041+ / Windows 11 x64 machine without Python, Node, or developer tools, test installation, resumed setup, all configured features, optional engine setup, retained data on upgrade, owned shutdown, and explicit user-data removal on uninstall. Existing external engines must survive shutdown.

The [frozen codec audit](release-codecs.md) identifies both FFmpeg builds and
the release work for each one.

### Prototype installer upgrade check (Clean-Windows VM Runbook)

Use a clean standard-user Windows 10 19041+ or Windows 11 x64 VM (without
system Python, Node.js, or Electron) and copy the two compiled LGPL installers
from `.local/vm-test-kit/`:

| Artifact | SHA-256 |
| --- | --- |
| `Amika Prototype Setup 0.0.9.exe` | `af5b351efcb37b2f44aae53b7fa91f22e4fe84b500274a0c8629998d334d9512` |
| `Amika Prototype Setup 0.1.0.exe` | `a4c0719505ede2e1fb08ffd1d155098606624afabdefd8ceb963e7de7f7a3ee6` |
| Installed `Amika.exe` (`0.0.9` / `0.1.0` LGPL bundle) | `d57962a5a8e1d8cba65776d63ed8bb4b66a8b1a0fae01cc3ce0e044664fd0a37` |

Both installers share AppId `{95A862BF-6F5C-48A2-BB95-5D131D06E91A}`, install
to `%LOCALAPPDATA%\Programs\AmikaPrototype`, and store data in
`%LOCALAPPDATA%\AmikaPythonPrototype`. Record the VM Windows build
(`(Get-CimInstance Win32_OperatingSystem).BuildNumber`) before starting.

1. **Fresh install (`0.0.9`) & resumed Setup:** Run `Amika Prototype Setup 0.0.9.exe`
   at the default path. Verify the Installed Apps entry (`0.0.9`), desktop
   shortcut, and Start Menu shortcut. Launch from a shortcut, save the language,
   close Setup at the next step, reopen via shortcut and confirm it resumes at
   that step. Close Amika and record hashes with PowerShell below.
2. **In-place upgrade (`0.0.9 -> 0.1.0`):** With Amika closed, run
   `Amika Prototype Setup 0.1.0.exe` over the default path. Confirm Installed
   Apps shows a single entry at `0.1.0`, `settings.json` and `setup-progress.json`
   hashes are unchanged, and launching from the shortcut resumes Setup at the
   saved step. Also run the read-only offline doctor from PowerShell:
   `& "$env:LOCALAPPDATA\Programs\AmikaPrototype\Amika.exe" --setup-doctor --data-dir "$env:LOCALAPPDATA\AmikaPythonPrototype"`.
3. **Running-app uninstall block:** With upgraded Amika still open, start
   uninstall from Installed Apps. Confirm Windows prompts to close Amika, cancel
   the uninstall, and verify Installed Apps and `Amika.exe` remain intact.
4. **Uninstall keeping data (default No):** Close Amika and uninstall via
   Installed Apps. Verify the Installed Apps entry, program directory, and
   shortcuts are removed. Choose **No** at the prototype data prompt and confirm
   `settings.json` and `setup-progress.json` still match their recorded hashes.
5. **Uninstall removing data (Yes) & external isolation:** Create a sentinel
   file in `%LOCALAPPDATA%\Amika\keep.txt` (simulating a separate folder),
   reinstall `0.1.0`, and uninstall choosing **Yes**. Confirm
   `%LOCALAPPDATA%\AmikaPythonPrototype` is removed while
   `%LOCALAPPDATA%\Amika\keep.txt` survives untouched. Silent uninstall
   preserves data; if removal fails, uninstall stops and leaves remaining files
   so the user can retry.

PowerShell hash check commands inside the guest VM:

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath ".\Amika Prototype Setup 0.0.9.exe", ".\Amika Prototype Setup 0.1.0.exe"
Get-FileHash -Algorithm SHA256 -LiteralPath "$env:LOCALAPPDATA\Programs\AmikaPrototype\Amika.exe"
Get-FileHash -Algorithm SHA256 -LiteralPath "$env:LOCALAPPDATA\AmikaPythonPrototype\settings.json", "$env:LOCALAPPDATA\AmikaPythonPrototype\setup-progress.json"
```

The source chat plan in `migration-plan.md` records the current Witch-only character scope. Its historical instruction to update/archive the original repository is superseded by this chat's read-only boundary. Project helper files are allowed by the current explicitly invoked creation skills, and this separate repository uses the standard `src/amika` layout.
