# Amika Python

Amika is a native Windows AI companion with the Witch Live2D character, conversation, voice, continuous vision, evidence-backed memory, and Foto / PAP image generation.

Witch is the only character in the current product scope. Avatar development,
setup, animation and release acceptance focus on Witch; other character models
are retired. Witch assets remain external until their provenance and
redistribution terms are approved in the release manifest.

This is a separate Python migration repository. The existing `../my waipu` implementation remains a read-only behavioral reference. Source plan: Codex chat `01a1d40a-8482-7da1-88ec-c5a115e34d21` and its `docs/windowsPythonMigration.md`.

## Required user experience

1. Run `Amika Setup.exe`, install for the current user, and launch from a shortcut.
2. Complete native **Penyiapan Amika**: choose Indonesian or English and explicitly select the Witch assets, configure chat, then optionally voice, microphone, vision, **Foto / PAP**, and **Memori**. Users supply credentials. Optional engines require hardware/disk checks and an explicit download/license review.
3. Save progress after each step. Downloads resume safely; interrupted work offers retry. Skipped optional features remain available in Settings.
4. **Mulai Amika** checks required services and shows the avatar. Startup failures have visible retry actions. Returning users reuse saved settings.
5. The tray exposes Settings, monitor, avatar controls, and Exit. Shutdown cancels work and stops only application-owned processes.

## Required implementation

All authored application code moves to Python, including GUI, services, provider adapters, audio, vision, memory, PAP, and animation controllers. Third-party SDKs and model data retain their implementation and distribution terms. No authored JavaScript, Electron, or Node runtime is part of the completed application.

Use Python 3.11 x64, PySide6/Qt Widgets, a vetted native Cubism binding and Qt OpenGL, async provider clients and native commands/events, Windows integration and DPAPI, a PyInstaller directory bundle, and an Inno Setup installer. The finished application owns no web server. Optional inference runtimes remain isolated and may retain local APIs. Target Windows 10 build 19041+ and Windows 11 x64. User data belongs under `%LOCALAPPDATA%/Amika` in the released app; development checks use isolated repository paths.

Cloud features require network access and credentials. Local features require compatible engines and weights. Preserve existing behavior and formats rather than replacing detailed controllers with generic movement or inventing memory evidence.

## Acceptance

Follow the seven phases in `docs/migration-plan.md`: native feasibility; service foundation; conversation/audio; animation/desktop; vision/memory/PAP; native setup; Windows release. Native rendering and audio need actual-device verification. A launcher or installer prototype is not full migration completion.
