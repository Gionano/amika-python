# Amika Python repository guidelines

## Scope and boundaries

- Keep local file writes inside this repository. `../my waipu` is a read-only migration reference. Never run its application, install dependencies there, alter Git state, or modify its files.
- Continue on `codex/python-migration`. Do not reinitialize Git or overwrite unrelated changes.
- All Amika-authored runtime code is Python. Do not embed the JavaScript application, Electron, Node.js, or a web-view renderer as a migration shortcut. Third-party native libraries retain their implementation and licenses.
- Read `PRODUCT.md`, `STATUS.md`, and `docs/migration-plan.md` before implementation. Keep status evidence truthful: scaffolding, mocked verification, real-device checks, and release acceptance are distinct.

## Architecture and implementation

- Target Python 3.11 x64, a `src/amika/` package, PySide6 native UI, and async services. Qt owns the GUI thread; I/O and AI work must not block it.
- The accepted chat plan supersedes the older migration document: native commands/events replace the application-owned HTTP/WebSocket server. Optional AI engines may retain their own APIs. Target Windows 10 build 19041+ and Windows 11 x64.
- Native Cubism integration is a feasibility gate. Verify the actual local model and Windows overlay before committing to the full animation port. No private model assets enter Git or distributable builds by default.
- Keep optional AI engines separate from the core environment. A frozen executable cannot serve as a Python interpreter for venv/pip.
- Use explicit user-data directories; tests and development checks use isolated paths inside this repository. Do not inspect or import existing user state automatically.
- Protect credentials using Windows DPAPI CurrentUser. Secrets are separate from ordinary settings, exports, logs, and status events.
- Preserve provider cancellation/deadlines, playback acknowledgment, turn ownership, evidence-based memory, monitor-presence capture cancellation, image admission limits, safe paths, and owned-process cleanup.
- Imported data must be explicitly selected, validated, and backed up. Preserve the reference settings and memory formats as features migrate.

## Verification and collaboration

- Use deterministic provider/device fixtures. Do not contact configured real AI providers or install optional models during automated checks.
- Port meaningful regression scenarios with their owning feature. Record native rendering, audio, packaging, and clean-machine results separately.
- Give subagents non-overlapping files and explicit read-only reference constraints. Project helper definitions live in `.cursor/agents/` and `.cursor/skills/`; these are reusable prompts, not a claim that Codex automatically discovers them.
- Keep `STATUS.md` current with completed deliverables, commands/results, gates, and the next concrete tasks.
- Release completion requires full feature parity and a clean Windows install/setup/start/upgrade/uninstall test without system Python, Node.js, or Electron.

## Publish every Amika update to Cloudflare R2

Every completed update to the shipped app, installer, or bundled resources
has standing authorization for immediate publication to the prototype channel.
Build, sign, verify, and publish in the same task without asking again unless
the user explicitly requests a local-only build or defers publication. Skip
intermediate builds and changes limited to documentation or tests.

1. Authenticate the [live manifest](https://buckets.amika-is.me/updates/prototype/latest.json)
   and its signature. Default to the next patch above the live version. Keep
   the app, project, and installer versions aligned. Never downgrade the channel.
2. Follow [the updater guide](docs/native-updates.md) for testing, packaging,
   signing, and staging. Run `scripts/prepare_update.py verify --root <stage>`.
   Test the upgrade from the previous version with its updater or its
   `scripts/probe_update.py --root <stage>` before publishing.
3. Use the configured rclone remote `amika-r2:amika-models/updates/prototype/`
   with `--s3-no-check-bucket`. Keep `v1/` and `updates/stable/` untouched.
   Never inspect credentials or upload a whole build directory.
4. Upload only `<version>/AmikaSetup.exe` and `<version>/changelog.json` first,
   then `latest.json.sig`, and `latest.json` last. Verify each object's SHA-256
   by reading it back before proceeding. Never overwrite a versioned file
   with different contents. Use `--header-upload` to set `Cache-Control`
   to `public, max-age=31536000, immutable`
   for versioned files and `public, max-age=60, must-revalidate` for metadata.
5. Verify all four public files, cache headers, signature, installer size and
   SHA-256, and download resume using an isolated updater profile. Record the
   version, public URL, and results in `STATUS.md`. Retry failures safely and
   report any unresolved blocker. Track desktop installation and restart separately.

## Language
- Reply in English, terse: changed files + how to test. Don't restate the task.
- Code, comments, commit messages, docs: English.
- Don't re-read the whole repo; use rg and open only relevant files.

# Security & File Exclusions
- NEVER read, print, search, or modify `.env`, `.env.*`, `*.key`, `*.pem`, or any file containing API keys, tokens, or passwords.
