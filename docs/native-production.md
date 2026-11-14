# Native avatar production route

The native Core overlay consumes the same validated private model snapshot and
owned renderer process as normal avatar startup. Qt owns its window and timer;
Core is evaluated once per animation tick. Repaint, framebuffer capture and
reports reuse copied frame state. Legacy rendering remains an explicit option.

## Explicit renderer selection

Select Native Core in setup or use `--renderer native-core` with `--core-dll`,
`--core-sha256` and `--shader-dir`. The reviewed development artifacts must be
explicitly selected from this repository's `.local` SDK layout. No SDK is
discovered, downloaded, copied into the bundle or inferred from a wheel.

Renderer preferences live separately in `avatar-renderer.json` under the chosen
application data directory. Reads, artifact/bank admission and atomic saves run
in owned filesystem workers. Corrupt preferences are preserved and rejected;
an explicit selection can be used for recovery. Candidate failure keeps the
previous active avatar. Automatic context recovery uses the active selection.

An optional `--bank-dir` selects an entire external bank. Preparation records a
bounded immutable file manifest; the renderer rechecks and pins every selected
file and its ancestry through native disposal. No bank assets enter saved
preferences, Git or the distributable. The manifest contains names, sizes and
hashes only. Mutated files, traversal, reparse points and active XML reject
admission.

## Playback and native controls

`AvatarPlaybackRelay` observes the player's existing clock without starting a
device. Begin, position, finish and cancel messages carry the complete playback
identity, model session, ordered sequence and consumed-frame clock snapshot.
The child mirrors that clock for speech and banks. Leading/final pauses do not
advance voice time. Completion still requires the player's drain acknowledgment.
Duplicate unchanged positions are suppressed; changed pause progress is retained.
Failed active delivery retires its renderer. Stale previous-model messages cannot
retire or animate the new owner.

Framing profiles are selected explicitly. Standard framing uses visible model
bounds; Witch framing adds the reference rest framing and body lean. Explicit
Witch half mode hides parts 29, 30 and 74. The current reference's default half
body hidden-part list is empty, so this is a native option rather than claimed
default parity. Wing control requires the admitted expression named `翅膀` as
well as its real parameter. A parameter alone does not establish that capability.

Witch's current metadata declares eighteen expressions outside its model folder.
Native Core preparation admits these only against the explicitly selected bank's
exact expression file catalogue, sizes and hashes. Generic model admission still
rejects external paths; MOC, textures, physics, motions and other references stay
inside the selected model folder. No additional expression is discovered or
registered automatically. The current eighteen entries contain no `翅膀` expression,
so Wing control remains unavailable for this selection.

An owned filesystem worker first creates a complete flat snapshot with an exact
`original-model3.json` backup. Every expression is rechecked against the pinned
bank during copying. The first Core preflight receives only that private snapshot.
A second owned snapshot applies catalogue-dependent torso physics once, retains
the verified backup, and must pass a final catalogue check. Both copies remain
owned through cancellation and failures. Backup identity and bytes belong to the
authenticated journal and hash manifest; the backup is excluded from native asset
references. Cleanup removes only authenticated known files. Selected source and
bank files remain unchanged.

Setup validation, renderer preference saves, and restart use this same explicit
bank admission in workers. Failed candidate preparation preserves the activated
model and renderer selection. The earlier five-asset diagnostic copy remains
historical evidence; current expression checks use the actual selected metadata.

Production diagnostics cycle the admitted expression catalogue and require each
command's acknowledgment, current expression ownership, completed fade-in, and a
later presented Core generation. Reports include bounded final parameter samples
and native framing bounds. Bank face composition can overwrite shared expression
parameters; these checks establish import and native command behavior, while full
visual/controller parity remains a separate gate.

`AvatarProxy.start_motion(group, index, track, loop, weight)` returns a request
identity; `motion_started` provides a proof-owned `MotionHandle` after the child
acknowledges admission. `cancel_motion(handle, fade_out=0)` requires that owner
and model session. Idle/action tracks retain independent ownership and outgoing
fades. Commands are bounded and execute on the child GUI thread.

`animation_events` carries ordered began/UserData/finished batches after successful
Core evaluation and GL paint. Activation precedes delivery; contiguous sequences,
frame generations and model sessions fence stale or replayed batches. Terminal
events retire queued commands and beat pending acknowledgments. UserData strings
are opaque data. Full transport envelopes are limited to 64 KiB, including Unicode
encoding and private transport identity. Reports expose bounded event/error counts
and explicitly registered virtual samples, separate from real Core counts.

The production probe enables motion checks only when the explicitly selected
model declares the `Diagnostic` group. Original Witch metadata has no motions:
the ignored local diagnostic derivative uses its raw assets/physics, retains an
exact original metadata backup, and adds controlled curves/UserData. That evidence
tests native rendering and wire behavior with synthetic events; it does not claim
events exist in the original Witch model or close full visual parity.

The selected reduced-texture diagnostic retains Witch's original MOC and raw
physics while limiting texture dimensions to 2048. Its context-recovery checks
are recorded separately from full-resolution and overlapping replacement checks.
Actual native allocation failures propagate the bounded `memory_exhausted` code
through the child/proxy; cleanup and context-loss precedence remain intact. This
cause classification does not increase available Windows commit capacity.

Passive SVG comics are validated once and painted with native QPainter/Qt SVG.
Timeline sampling occurs on the owning animation tick; painting never advances
the clock or evaluates Core. Trigger/expiry use the admitted consumed-PCM speech
clock. Painting reprojects the immutable current layout through the exact Core
matrix at rounded framebuffer dimensions. Bank/comic configuration currently uses defaults.
The separate [deterministic frame diagnostic](native-frames.md) records complete
Witch composition, same-generation buffered/eager pixels and source/frozen equality.

Manual `neutral`, `netral` and null expression selections clear the current and
all outgoing expressions, matching the reference command. Parent native commands
use a canonical `neutral` ACK name; the requested model catalogue remains intact.
Clear commands are fenced by current ready renderer ownership. Native reports
set `cleared` only when no current/outgoing entry survives, and `presented` only
after a later evaluated frame paints. A declared `neutral` asset is retained as
data and is not started by the manual command. This command does not cancel
speech, banks, motion tracks or playback ownership.

Qt timer updates are coalesced while an evaluated frame awaits painting. Reports
count unique painted generations separately from repaints. The FPS denominator
includes active stalls and freezes when native rendering stops.

Witch uses the admitted buffered snapshot layout after neutral setup. The full
tuple snapshot API remains available, while normal painting avoids materializing
coordinate tuples. The Core renderer child retains a finite generation-zero
collection threshold of at least 100,000; higher or zero existing thresholds,
other generations and the configured enabled state are preserved. Cleanup restores
the child configuration. This policy does not change the main GUI process or
establish a memory cap. Anonymous working-set and frame-tail measurements remain
separate diagnostic evidence.

## Evidence boundaries

Deterministic player fixtures prove consumed-PCM relay and ownership behavior.
Accepted event counts alone cannot prove physical playback, AEC, intelligibility
or device switching. Production reports keep `device_playback_coupled` false
until that separate acceptance gate passes. Physical audio remains preparation-only.

Source/frozen route, switching, controlled Qt context recovery, cleanup and
packaging results are recorded in `STATUS.md`. Controlled context teardown and
injected notifications do not establish actual GPU reset or Windows sleep.
Offscreens/enhanced blend modes still reject explicitly. Complete visual parity,
mixed-DPI hardware, SDK/default-avatar release review and clean-Windows
install/setup/start/upgrade/uninstall remain unaccepted.
