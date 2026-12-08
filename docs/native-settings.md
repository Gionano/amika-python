# Native settings and setup

Native setup and **Settings** now persist language, provider profiles and slots,
optional feature preferences, Vision controls, selected Foto/PAP inputs, memory
preferences and screen/camera permissions. Settings and credentials retain their
version-1 formats in the explicitly selected application-data directory.
Existing user data is never imported automatically.

## Setup and editing

The wizard saves these checkpoints: language, avatar, chat, voice, hearing,
vision, Foto/PAP, memory, privacy and start. Required chat remains separate from
the optional feature forms. **Skip this feature** disables only that form's
preferences and saves its checkpoint; it does not install an engine or silently
select another provider. Privacy remains an explicit form. On restart, settings
and checkpoints are revalidated, and the explicitly saved avatar is checked by
an owned worker before resuming the first unfinished step. A saved checkpoint
is configuration evidence, not a real-device or provider-health acceptance.

Open **Settings** / **Pengaturan** from chat, Setup, or the Amika tray icon
while chat is running. The current editor has
independent Language, Avatar, Voice, Hearing, Vision, Foto/PAP, Memory, Privacy
and Providers drafts. Setup and Settings share the same saved avatar/renderer
choice and owned background import service.

Provider controls expose profile ID, adapter, endpoint, model, slot parameters
and timeouts. Eligible slots can follow the chat provider or be disabled.
Advanced profile JSON preserves admitted model overrides and capability flags.
The Providers form can edit a standalone profile and the supported slots;
it is not an additional setup checkpoint.

The Vision form saves the monitor's default region in physical desktop pixels,
the minimum time between analyses, the maximum image age, and separate
screen and camera change thresholds. It also saves a screen image width cap and
JPEG quality for each source. The region can use negative desktop coordinates.
Continuous capture requires activation in the monitor, and fresh inspection
requires its own action. Screen and camera permissions are saved in Privacy.
See [native Vision](native-vision.md) for details.

To save a camera, choose **Find cameras** in the Vision form, select a device,
then save the form. Discovery lists camera metadata. The saved document stores
only a fingerprint of the device ID. Select **No preferred camera** and save to
clear the preference. Use **Choose camera** in the Vision monitor to find the
saved device after restart.

Foto/PAP settings save provider, preset, endpoint, explicit LAN permission,
card/reference/workflow/mapping paths, quota, cooldown and queue size, plus an
origin-bound Cloudflare token. Memory exposes its enabled preference, writer
and embedding slots, managed-embedding preference and device choice. Saving a
managed preference installs or starts no model. See [Foto/PAP](native-pap.md)
and [memory](native-memory.md) for the actual runtime and acceptance boundaries.

## Launching the companion

On the final Setup page, choose **Start Amika** / **Mulai Amika**. Amika
checks the saved Chat configuration and its credential binding locally,
verifies the saved Witch selection, then opens chat once Witch is visible.
Setup hides and the tray owns the companion controls. The start checkpoint
is saved after both windows open. Use **Test connection** in the Chat step to
check whether the configured provider responds. Closing chat or choosing
**Exit** in the tray closes Witch and stops the companion.

Returning users with completed Setup steps reopen on the final page. If a
startup check fails, Setup stays visible and offers **Retry Start Amika**.
**Open text chat** and **Test avatar** remain available as separate actions.

## Start with Windows

Open the packaged Amika from its normal shortcut, then open text chat.
Right-click the Amika tray icon and check **Start with Windows** /
**Mulai bersama Windows** to launch the same Amika entry point at sign-in.
The option is off by default. Uncheck it to remove the current Windows user's
registration. Windows Startup settings can independently block registered apps.

This option applies to the packaged app's default data location. Source runs,
diagnostics and launches with an explicit data directory omit it.

## Avatar imports and renderer choices

Choose an explicit model file, avatar folder or ZIP. Folder/ZIP discovery returns
at most 64 model candidates; ambiguous selections require an explicit model.
Import copies only the selected metadata and declared assets into a private,
exclusive `avatar-imports/<id>` directory under the selected data root. It
preserves exact original metadata and untransformed physics, records a backup
and hashed receipt, and validates the copied references. Imported copies remain
inactive until **Save this form** selects them.

Admission rejects traversal, Windows path aliases, links/reparse nodes,
hardlinks, duplicate archive names, encryption and unsupported ZIP compression.
Limits include 8,192 source entries, 4,096 selected files, 128 MiB per asset,
512 MiB total, 8 MiB metadata, 8,192 texture dimensions and 128 Mi aggregate
texture pixels. Actual decompression and copies are bounded. Paths within the
selected managed import store require a complete validated receipt, backup and
current hashes before selection or reload; typing an incomplete import path
cannot bypass publication.

The Avatar form exposes the compatibility renderer or explicit Native Core DLL,
reviewed SHA256, shader directory, optional expression bank, profile, body mode
and wing controls. Validation checks selected files and renderer inputs on a
worker. Native overlay rendering still requires a separate avatar test. Imports
do not grant redistribution rights or bundle private assets; licensed-default
provenance and full visual acceptance remain release gates.

With a Witch overlay running, right-click the Amika tray icon. In chat opened
from Setup, choose **Witch avatar**. In standalone avatar mode, the same actions
appear in the main tray menu. Uncheck **Show Witch** to hide the overlay and
check it again to restore it. **Click-through** passes input to the desktop
behind Witch. Choose **Edit position and size** or press **Ctrl+Alt+E** to
reposition the overlay. Drag the top grip to move Witch, or drag an edge or
corner handle to resize it at the Witch preset's portrait ratio. Leaving edit
mode restores the previous click-through setting. A newly activated renderer
starts visible with edit mode off.

Release Witch after moving or resizing to save its bounds for that monitor.
**Reset position and size** returns it to the default size at the bottom-right
of the current monitor's work area. Startup
restores the last used monitor's bounds relative to its work area. If the
monitor is disconnected, Witch opens within the primary monitor's work area
and retains the original record. Placement is saved to
`desktop/avatar-placement.json` in the selected app data directory. Monitor
identifiers are hashed before storage.

The native Windows tray shows the active global shortcut for each command.
If Windows reserves a preferred shortcut, Amika tries the reference fallbacks
in order. You can use the tray command when all three bindings are unavailable.

| Command | Preferred | Fallbacks in order |
| --- | --- | --- |
| Mute microphone | Ctrl+Alt+Shift+M | Ctrl+Alt+Shift+F9, Ctrl+Alt+Shift+F10 |
| Edit Witch position and size | Ctrl+Alt+E | Ctrl+Alt+Shift+E, Ctrl+Alt+Shift+F11 |
| Show or hide Witch | Ctrl+Alt+H | Ctrl+Alt+Shift+H, Ctrl+Alt+Shift+F12 |

To customize shortcuts, create `shortcuts.json` in your selected app data
directory or set `DESKTOP_SHORTCUTS_PATH` to a file you choose. Restart Amika
and check the assigned key in the tray menu. Omitted commands use their
built-in settings.

```json
{
  "toggleMuteMic": {"preferred": "Ctrl+Alt+Shift+M"},
  "toggleEditMode": {"preferred": "Control+Alt+F8", "fallbacks": ["Ctrl+Alt+F9"]},
  "toggleAvatarVisibility": {"preferred": "Ctrl+Alt+H", "fallbacks": []}
}
```

`SHORTCUT_MUTE_MIC`, `SHORTCUT_EDIT_MODE`, and `SHORTCUT_HIDE_AVATAR` override
the respective preferred keys. An empty `fallbacks` list disables fallback
bindings for that command. Windows bindings accept Ctrl, Alt, Shift, and Win
with letters, digits, F1–F24, and named navigation, keypad, and media keys.
Amika leaves `Ctrl+Shift+M` available for other apps when choosing a microphone
binding. The file is read-only to Amika and limited to 16 KiB, with up to 32
fallbacks considered per command.

When chat and the Witch overlay are open together, the overlay shows Amika's
latest visible reply text, including text-only replies. Captions show up to
three lines and disappear 6.5 seconds after the last update. Stop or **New chat**
clears the caption. The overlay also shows a brief notice when microphone mute
changes.

The avatar choice preserves legacy `setup-progress.json` version 1 and
`avatar-renderer.json` version 1. A shared bounded write-ahead journal and locks
make their paired publication recoverable after interruption. Its conflict token
covers only the model and renderer; unrelated provider settings and setup
checkpoints do not rebase the avatar draft. Changed unknown bytes or uncertain
lock owners preserve the journal and require explicit recovery.

Cancellation retires candidate results. Admitted saves finish once even after
close or timeout. After an interrupted import, use **Retry avatar recovery**
in Setup or **Retry cleanup** in Settings → Avatar. The worker retries any
retained cleanup and checks the selected data root for interrupted imports
before reading the durable choice. Opening the form performs an ordinary load.

On Windows, new imports record DPAPI CurrentUser ownership before staging and
claim each new node before writing file content. Recovery removes an unfinished
tree when its owner has exited and every remaining node matches a durable claim.
A flushed complete receipt preserves the import even if the process exits before
retiring its journal. Trees with a live or unconfirmed owner, missing or damaged
ownership, unclaimed nodes, or replacement identities remain on disk. This also
preserves partial imports created before journaling was available.

## Save, discard and conflicts

**Save this form** commits its admitted values against that draft's saved
version. Public settings and origin-bound credential changes publish through
the existing atomic transaction/recovery path. Setup records the matching
checkpoint after the settings commit. Navigation advances only after the
submitted revision completes; a late save cannot erase a newer draft or move
the user away from their current page.

**Discard this draft** restores only the selected form from the current loaded
document. **Reload this form** reads the latest document on a worker and updates
that form only if its draft has not changed during the read. Other dirty drafts
keep their values, credentials and original versions. Clean forms can receive
the newer saved document. A conflict preserves the draft until the selected
form is explicitly reloaded; saving another form never silently rebases it.

Closing a window cancels provider tests and retires callbacks. A disk write
already admitted to the worker still finishes once. The actual pending write,
registry and cleanup handles remain owned until their results and release are
confirmed; a timeout cannot make replacement safe. **Retry cleanup** reuses
those owners instead of replaying the submitted write. Errors shown to Qt are
fixed messages, without vendor payloads or credentials.

## Credentials and explicit tests

Credentials use Windows DPAPI CurrentUser and stay separate from ordinary
settings, exports, snapshots and status. A blank key keeps the stored
credential; **Delete saved credential** explicitly removes it. Moving a profile
to another origin requires a replacement key or explicit deletion. Draft keys
cannot reappear in public advanced fields or harmless-looking parameter values.
Cloudflare has a separate credential bound to `https://api.cloudflare.com`.

**Test selected provider** previews the selected draft and its credentials
without saving it. Only that explicit action constructs its registry and sends
a bounded request. Editing the form, changing pages/tabs or closing invalidates
late test results and cancels the request. The current runtime supports bounded
LLM/image-slot text completion and embedding health checks. STT/TTS tests
currently report unsupported; they do not record the microphone or play audio.
Photo planner testing is separate from real image generation.

`SettingsRuntime`, form widgets and a directly constructed `ChatWindow` perform
no storage or provider discovery in their constructors. Setup and Settings
windows submit their initial read to an owned asynchronous runtime. Qt owns the
widgets; file reads/writes, credentials and provider work run off its thread.

## Applying saved preferences

The explicit `--chat --data-dir ...` startup route asynchronously loads only the
selected settings directory. Setup can also open chat with its admitted saved
snapshot. Directly constructing a chat remains inert until a snapshot is
supplied or `load_saved_settings()` is called.

Setup broadcasts every accepted durable settings document to its existing
chats. `SettingsWindow.saved` also notifies accepted initial loads, reloads,
cleanup retries and saves that finish after the window closes. Closed controls
are not reloaded.

The newest admitted document becomes the shared target before synchronous
widget or cancellation callbacks run. Applying it fences chat, speech,
microphone/listener, vision, commentary, memory and photo work. Privacy admission
gates block new captures before retirement signals are emitted. Every affected
chat must confirm its old owner's cleanup before saved preferences are restored;
closed peers remain retained until their resources are actually released.
Failed cleanup keeps the pending snapshot and blocks replacement. Older startup
loads and delayed callbacks cannot replace the newest shared target, including
across chats sharing the same conversation policy.

Fresh settings leave optional features off. Saved enabled preferences restore
their controls and required opt-ins; voice-dependent automation/commentary and
hands-free hearing require their corresponding voice/vision/microphone choices.
Memory/PAP may prepare explicitly selected local state on workers when enabled,
but no engine is downloaded and no photo is generated merely by loading the
settings. Provider and device activity remains subject to each feature's
existing action, permission, readiness and ownership gates.

Screen and camera permissions guard direct temporary inspections, continuous
capture and source inventory. Revocation retires the source and cancels its
capture/inspection work; completed temporary descriptions are erased rather
than reused. An enabled Vision preference alone does not choose a source or
grant screen/camera permission.

## Verification and remaining work

Use fresh repository-local data. These regression and native probe commands
use synthetic provider/renderer/device fixtures; they do not use configured real
providers, existing user state or optional model downloads:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:TEMP = Join-Path (Get-Location) '.local/tmp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
.\.venv\Scripts\python.exe -m pytest tests/test_avatar_import_store.py tests/test_avatar_selection_store.py tests/test_avatar_settings_runtime.py tests/test_avatar_settings_form.py tests/test_settings_avatar.py tests/test_setup_avatar_settings.py tests/test_settings_forms.py tests/test_settings_runtime.py tests/test_settings_form_widgets.py tests/test_settings_wizard.py tests/test_setup_progress_extended.py tests/test_chat_preferences.py tests/test_settings_probe.py tests/test_settings_probe_cli.py -q -p no:cacheprovider --basetemp=.local/pytest-settings-new
.\.venv\Scripts\python.exe -m amika --settings-probe --data-dir .local/settings-source-new --report .local/settings-source-new/report.json
```

After rebuilding, use the same fixture entrypoint in the frozen prototype:

```powershell
.\dist\Amika\Amika.exe --settings-probe --data-dir .local/settings-frozen-new --report .local/settings-frozen-new/report.json
```

The probe exercises real selected-root settings/DPAPI persistence through native
forms with synthetic HTTP and model files. It exercises the actual folder/ZIP
importer, paired avatar store and off-thread validation without native rendering.
Native window trees are deleted on the GUI thread after worker and provider
cleanup is confirmed. Failed cleanup retains those roots for an explicit retry.
The probe reports real provider contact, avatar rendering, physical-device,
full-parity and release acceptance as false. A frozen fixture validates that
path in the rebuilt artifact;
it does not establish real-device or clean-machine installation acceptance.

To try the native Setup avatar importer and Settings editor with isolated data:

```powershell
.\dist\Amika\Amika.exe --data-dir .local/avatar-manual-new
```

Choose an avatar folder or ZIP, select a candidate, import it, then save the
avatar draft. Renderer validation and the separate avatar preview retain their
own failure/cleanup gates. Private imported files stay in this selected data
root and do not enter the executable bundle.

To open the saved native configuration explicitly:

```powershell
.\.venv\Scripts\python.exe -m amika --chat --data-dir .local/data
```

Provider/model/license review, verified managed-engine installation and recovery,
the evidence-bearing uncertain photo
reconciliation flow, physical capture/audio/image checks and clean Windows release acceptance
remain unfinished. Source/frozen fixture success is distinct from those gates.
Exact regression, probe, comparison and rebuilt-artifact evidence belongs in
[STATUS.md](../STATUS.md).
