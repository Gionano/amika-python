# Windows application updates

To test the first live upgrade, start an installed 0.1.23 prototype. Open
**Settings → Updates** and select **Check for updates** or **Retry**. The
[prototype channel](https://buckets.amika-is.me/updates/prototype/latest.json)
offers 0.1.24, a version-only test of the update path.

## Using the updater

**Settings → Updates** shows the installed version and manual check button.
The installed app checks after 30 seconds and every six hours by default.
Automatic downloads start disabled. The switches save immediately. Source
launches, custom data folders, smoke tests, diagnostics and component-only
setup do not start the service.

The popup opens in the top right of the active screen's work area. **What's
new** shows the full localized notes. **Later** hides that version for 24 hours.
During a download, closing the popup leaves the transfer running. Pause,
resume, cancel or retry in Settings. A network interruption preserves the
partial file. A failed network refresh leaves a verified installer usable.

**Restart & Update** is the only installation action. Finish unsent messages,
save or discard drafts, and let pending saves and engine work finish. Amika
asks before interrupting active chat, playback, hearing, vision or image
generation. It checks again before closing. If startup fails, reopen Amika
from the Start menu. Retry in Settings or run the correct prototype installer
manually to repair the installation. Keep the data directory.

Fresh interactive installs offer optional components. Setup recognizes an
upgrade by the per-user channel registration and an existing Amika executable.
An upgrade uses the registered directory and core files only, even when Setup
receives a full or custom selection. Startup leaves unfinished component
reviews in **Settings → Local engines**. Uninstall keeps the separate,
default-off data removal confirmation.

## Local release checks

Run the following commands at the repository root with the development
environment active. The examples use the existing audited LGPL codec input
and local Inno Setup compiler. They assume a 0.1.24 checkout and a local
0.1.25 test candidate. Choose a higher version and fresh output names when
the checkout changes. Staging and rehearsal leave the public channel unchanged.

```powershell
$python = '.venv/Scripts/python.exe'
$build = @{
    Installer = $true
    CodecCandidate = '.local/codec-replacement-20261129/candidate'
    IsccPath = '.local/installer-validation-20261128/compiler/ISCC.exe'
}
./scripts/build_prototype.ps1 @build -OutputName verify24
./scripts/build_prototype.ps1 @build -OutputName verify25 -CandidateVersion 0.1.25
```

The second build copies the application source and explicitly listed build
inputs under `.local/verify25/source`. It updates the package, project and
installer versions in that copy. Both builds compare the frozen Amika
modules in both executables with their build inputs and verify the embedded
helper digest, dependency notices and codecs.

Use the original signing account on the build host. The prototype signer is
protected by Windows DPAPI CurrentUser. Its public Ed25519 key is pinned in
`src/amika/updates/manifest.py`. Replacing the identity would break the
update chain for existing installations. Keep the signer outside source
control, bundles and upload directories.

Create a UTF-8 `.local/verify25/notes.json` with `en` and `id` arrays of
one to 24 plain-text lines each, up to 400 characters per line. Stage the
installer in a fresh local directory.

```powershell
$stage = '.local/verify25/r2'
& $python -B scripts/prepare_update.py stage --root $stage `
    --installer '.local/verify25/Amika Prototype Setup 0.1.25.exe' `
    --notes '.local/verify25/notes.json'
& $python -B scripts/prepare_update.py verify --root $stage
& $python -B scripts/probe_update.py --root $stage
& .local/verify24/dist/Amika/AmikaUpdater.exe --verify-staged "$stage/updates/prototype"
```

The probe uses the actual signed bytes with an HTTP fixture, interrupts the
transfer at 128 KiB, reopens the profile, resumes via HTTP 206 and verifies
the complete installer. It checks the request and aborts before the commit.
The frozen helper independently checks the signature, newer version, size
and digest. Neither command starts an installer. The same-version helper
should reject the release with exit code 1.

## Trust and restart

The app accepts only the pinned channel at
`https://buckets.amika-is.me/updates/`. The signed document fixes the
platform, version, size, SHA-256, localized notes and relative installer path.
Redirects and alternate origins are rejected. Stable builds still require
approved signing and Authenticode publisher pins.

The launcher starts a digest-checked copy of `AmikaUpdater.exe` outside the
installation directory before creating its worker job. The helper checks the
registered parent process and both inherited pipes. A saved request alone
cannot start Setup. A matching prepare and commit, successful shutdown,
parent exit, released launcher mutex and exclusive update-store ownership
are required. The helper checks the installer again, invokes silent core-only
Setup, checks the exit code and registration, then launches `--after-update`.
Confirmation requires the expected version and process ID after GUI readiness.
An interrupted attempt needs user action. There is no automatic rollback.

## Publication and acceptance

Only the contents under the staged `updates/prototype/` prefix belong on R2.
The release-host adapter in `scripts/prepare_update.py` accepts a separately
authenticated S3 client. It writes the versioned `AmikaSetup.exe` and
`changelog.json` with immutable caching, reads back each object for validation,
then writes and verifies `latest.json.sig` and `latest.json` with a 60-second
cache lifetime. Stage and verify commands never publish. The engine catalog
under `v1/` is independent.

The [0.1.24 publication check](../STATUS.md#prototype-0124) verified a live
download and resume in an isolated profile. Desktop acceptance still requires
a registered Windows install, clean shutdown, real silent Setup, relaunch into
the saved companion, and verification of existing data, shortcuts, startup
preference and engine receipts. Record those observations
separately from fixtures and clean-machine install and uninstall results.
