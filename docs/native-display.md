# Native display diagnostics and acceptance evidence

`amika.desktop.display` observes Qt screen metadata and plans avatar placement
without changing Windows monitor layout or scaling. Monitor names, manufacturer
names and serial numbers are not inspected or reported. Each current inventory
uses anonymous ordinal indices; these are observations, not durable monitor IDs.

`screen_inventory()` reads QScreen metadata on the GUI thread and returns frozen
snapshots: logical bounds, available bounds, Qt device-pixel ratio and logical /
physical DPI. `inventory_report()` labels explicitly observed inventories as
`qt_native_observation`; its default label is `deterministic_fixture`. Monitor
count and distinct DPR count are descriptive only. `mixed_dpi_verified` remains
false until same-session rendered evidence establishes the required transition.

`ScreenEvents` retains app/screen subscriptions and queues/coalesces geometry,
available-bounds and DPI notifications onto its Qt thread. Changes emit a fresh
anonymous inventory with a revision; duplicates emit no new revision. Removed
screens are disconnected, and close fences queued/late updates. Shutdown should
close the observer on its GUI thread. Consumers should retain the revision and
model generation when scheduling renderer placement and discard stale results.

`plan_placement()` preserves the requested logical avatar size and clamps its
position inside one explicitly chosen screen's available bounds, including
negative desktop coordinates and taskbar insets. A screen smaller than the
avatar is rejected rather than silently shrinking it. Avatar bounds match the
renderer admission: 64 through 2048 logical pixels per dimension and bounded
coordinates. Screen and pixel extents are bounded separately.

`framebuffer_evidence()` compares the rendered physical image size with logical
size multiplied by the renderer's Qt DPR. A one-pixel allowance in each dimension
accounts for fractional-scale rounding. Matching dimensions prove only that
sample's pixel sizing. They do not prove clipping, framing, visual quality or
cross-monitor behavior. A scaled diagnostic preview must retain its original
`framebuffer_image_size` for this check.

## Verification and remaining acceptance

The deterministic geometry/observer suite covers negative-coordinate placement,
taskbar bounds, preserved logical size, too-small monitors, fractional scales,
incorrect pixel size, bounded metadata, queued GUI-thread ownership, duplicate
notifications, removed screens and stale events after close. It does not change
the host's display settings or create mixed-DPI physical acceptance.

On 2026-11-13, a real Qt inventory read found one monitor at DPR 1.0 with logical
bounds `[0, 0, 1920, 1080]` and available bounds `[0, 0, 1920, 1032]`. This is
inventory evidence only; real mixed-DPI acceptance remains false.

```powershell
.venv/Scripts/python.exe -m pytest tests/test_desktop_display.py -q --basetemp .local/pytest-display-check
```

For physical acceptance, keep the source/frozen avatar session alive while moving
its window between real monitors with different scaling. Record each monitor's
anonymous bounds/DPR, actual renderer geometry, unscaled framebuffer dimensions,
successful frames and generation. Verify preserved logical size, visible bounds,
framing, drag behavior and cleanup, then repeat monitor removal/reconnection and
scaling changes. ScreenEvents inventories alone do not pass these checks. Real
GPU reset, Windows sleep/resume and capture backends beyond the scoped GDI check
below remain separately owned native gates.

## Source and frozen diagnostics

`--display-doctor` reads anonymous Qt monitor bounds, available bounds, DPR and
DPI without capturing any pixels or loading an avatar. `--avatar-display-probe`
requires an explicitly selected local model and repository `.local` storage.
It uses the existing isolated renderer, snapshot admission and process ownership.
The optional JSON report must also remain inside this repository's `.local`;
traversal and redirected paths are rejected. No existing application data is
imported or inspected.

```powershell
.venv/Scripts/python.exe -m amika --display-doctor --report .local/native-audit/display-inventory-new.json
.venv/Scripts/python.exe -m amika --avatar-display-probe --avatar '<selected model3.json>' --data-dir .local/native-audit/display-source-new-data --report .local/native-audit/display-source-new.json
dist/Amika/Amika.exe --avatar-display-probe --avatar '<selected model3.json>' --data-dir .local/native-audit/display-frozen-new-data --report .local/native-audit/display-frozen-new.json
```

By default the diagnostic checks each currently observed monitor, with a limit
of eight. Use `--monitor-index` to select one or repeat it for up to eight distinct
indices from the current doctor inventory. These indices are temporary ordinal
observations. Missing, duplicate, excessive or unavailable selections fail
visibly. The diagnostic places only its selected avatar and background window;
it preserves logical avatar size and restores the original geometry after each
check. It never changes Windows monitor layout or scaling.

## Scoped GDI capture exclusion

Each check runs in the owned renderer process, where native capture stalls remain
subject to the controller's process deadline. An opaque background window uses
the known RGB color `(17, 73, 131)`. The diagnostic obtains both owned windows'
native client corners through `GetClientRect` and `ClientToScreen`; it does not
infer physical crop coordinates from Qt logical coordinates. Their client bounds
must match, and the background must remain visible. Only the central physical
crop is sampled, capped at **512 by 768 pixels**. Changed crop coordinates abort
the comparison. Desktop or framebuffer bytes never cross IPC, enter JSON, or
get saved as screenshots.

The three timed stages collect counts rather than pixel images:

1. Hide the avatar by setting its opacity to zero, then confirm the known
   background occupies at least 99.5% of the crop.
2. Set the owned avatar's affinity to `WDA_NONE`, show it, and require at least
   2% of crop pixels to differ from the background. An invisible avatar or
   identical baseline cannot establish exclusion.
3. Set affinity to `WDA_EXCLUDEFROMCAPTURE` and require at least 99.5% background
   pixels again while the avatar remains rendered.

The actual capture backend is **GDI `BitBlt` with `CAPTUREBLT`**, using a bounded
top-down 32-bit DIB. `GdiFlush` completes writes before reading the bytes; the
alpha byte is ignored in background comparison. Native handle release is checked
on every path. Failed release withholds image evidence and retains the owned
resources for an explicit same-thread cleanup retry; another capture is blocked.
The display check restores capture protection, geometry and opacity, closes its
background window, and requires confirmed cleanup before publishing a passing
result. Failed cleanup remains failure on repeated close.

`gdi_exclusion_verified` is recomputed from admitted pixel counts, matching
framebuffer dimensions and restoration evidence. `SetWindowDisplayAffinity`
success or readback alone is insufficient. The result applies only to this GDI
crop on this tested host. `all_capture_backends_verified` remains false; Windows
Graphics Capture, Desktop Duplication, OBS and other supported capture paths need
their own comparisons. No full vision/capture service has been ported by this
diagnostic.

The renderer's unscaled framebuffer dimensions are compared against logical
size and its observed DPR, with a one-physical-pixel rounding allowance. The
controller also checks that renderer DPR matches the selected monitor. If checks
pass on actual monitors with distinct DPRs, `mixed_dpi_framebuffers_verified`
describes that dimension evidence only. `multi_monitor_dpi_verified` remains
false until visual framing, clipping, drag, monitor transitions and recovery are
physically accepted.

## Passive hardware-event observation

Append `--observe-display-seconds` to keep the tested avatar session alive after
the initial checks and collect bounded native screen/power notifications. The
accepted duration is **0 through 300 seconds**; zero is the default. Example:

```powershell
.venv/Scripts/python.exe -m amika --avatar-display-probe --avatar '<selected model3.json>' --data-dir .local/native-audit/display-observer-new-data --report .local/native-audit/display-observer-new.json --monitor-index 0 --observe-display-seconds 120
```

The observer never initiates Windows sleep, driver reset, display reconfiguration,
microphone capture or audio playback. It records anonymous screen revisions and
native suspend/resume notifications. During a user-performed suspend/resume,
the avatar session retires the old child, waits for native/worker cleanup proof,
and rebuilds the selected model. A recovered session records its successful
frames and geometry preservation separately as `native_power_recovery` evidence.
The number of observed notifications or recoveries is not physical acceptance.
Changes during the initial comparison abort rather than combine unrelated
captures. A screen change during the later passive observation updates metadata;
it does not retroactively establish a rendered DPI transition.

The reports retain `system_sleep_initiated`, `driver_reset_initiated`,
`physical_suspend_resume_verified` and `driver_reset_verified` as false. Actual
sleep, driver recovery, full visual DPI behavior and capture-backend acceptance
require user-present target-device checks. The current audio instruction remains
**preparation-only**; these diagnostics do not play speech or record microphones,
and `physical_aec_passed` remains false.

## Native evidence on 2026-11-13

The first source Witch diagnostic passed on the observed single DPR-1 monitor.
Its **420 by 620** physical crop contained **260,400 pixels**: background
**260,400**, unprotected avatar **164,546** background pixels, and excluded avatar
**260,400** background pixels. The actual framebuffer was **420 by 620** at
logical **420 by 620**, DPR **1.0**. Capture protection and geometry were restored,
native cleanup errors were empty, and owned workers stopped. Evidence:
`.local/native-audit/display-source-witch-first.json`.

The completed source and rebuilt frozen checks each passed for Witch and
IceGirl. All used the same 420-by-620 physical crop at DPR 1.0, with matching
420-by-620 framebuffer dimensions and restored geometry
`[750, 206, 420, 620]`. Background-only and excluded crops each contained
260,400 background pixels. The visible avatar stages contained:

| Runtime / model | Unprotected background pixels | Evidence |
| --- | ---: | --- |
| Source Witch | 164,561 / 260,400 | `.local/native-audit/display-source-witch.json` |
| Source IceGirl | 186,195 / 260,400 | `.local/native-audit/display-source-icegirl.json` |
| Frozen Witch | 164,546 / 260,400 | `.local/native-audit/display-frozen-witch.json` |
| Frozen IceGirl | 186,179 / 260,400 | `.local/native-audit/display-frozen-icegirl.json` |

All four reports record `gdi_exclusion_verified`, `framebuffers_verified`,
restored affinity/geometry and stopped owned workers as true, with no native
cleanup errors. `desktop_pixels_saved`, `multi_monitor_dpi_verified`,
`all_capture_backends_verified`, `physical_suspend_resume_verified` and
`driver_reset_verified` remain false. These reports do not establish the
physical audio gate or complete Windows release acceptance.

Frozen doctor, avatar, setup, silent WASAPI and audio preparation checks used
PATH containing only Windows directories, with `PYTHONHOME` and `PYTHONPATH`
removed. The rebuilt prototype and bundle inspection passed; build evidence is
`.local/build-native-display.log`. The frozen inventory still reported one
DPR-1 monitor in `.local/native-audit/display-frozen-inventory.json`. Source and
frozen IceGirl also waited for two seconds of passive observation and recorded
no native screen/power events. That short empty observation is not a sleep or
driver-reset test.

The full deterministic suite passed **1,081 tests**, with **2 skipped**, in
**59.07 seconds**; Ruff passed. Source/frozen native checks are separate from
those fixture results. Audio remained preparation-only: the frozen plan in
`.local/audio-capture-plan/display-frozen-plan.json` created no recording output
directory. No microphone or speech playback occurred.

The one-monitor **1920 by 1080**, DPR **1.0** inventory does not establish mixed
DPI. This is development-host GDI exclusion and framebuffer evidence only.
Physical Windows sleep, driver reset, other capture backends, audio AEC, complete
animation parity and clean-Windows release acceptance remain false or pending.
Latest source/frozen checks and deterministic totals belong in `STATUS.md`.
