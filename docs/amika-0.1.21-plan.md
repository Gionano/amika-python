# Amika 0.1.21 — Modern Settings & Component Installer

## 1. Summary

Redesign Amika’s Settings interface with a modern, cohesive Windows 11-inspired appearance, simplify license acceptance, and fix the missing component installation flow.

Keep everything native Python and PySide6, preserving existing functionality, settings compatibility, and R2 download verification.

## 2. Settings UI redesign

### Visual design

| Element | New design |
|---|---|
| Navigation | Left sidebar with icons and highlighted selection |
| Background | Soft neutral background |
| Cards | Rounded corners, subtle borders, grouped controls |
| Accent | Lavender purple `#8B5CF6` |
| Typography | Segoe UI Variable with Segoe UI fallback |
| Controls | Modern switches, dropdowns, sliders and inputs |
| Themes | Light and dark, following Windows by default |
| Animations | Subtle 150–200 ms transitions |
| Spacing | Consistent 8 px spacing system |

Create reusable native Qt components and centralized theme styles shared across Settings, Setup, and Local Engines.

### Settings layout

```text
┌──────────────────────────────────────────────────────────┐
│  Settings                                            ✕   │
│                                                          │
│  ┌─────────────────┐  Personality                       │
│  │ Search settings │  Customize how Amika interacts.    │
│  └─────────────────┘                                     │
│                       ╭───────────────────────────────╮  │
│  ⚙ General            │ Personality mode              │  │
│  ◉ AI Providers       │                               │  │
│  ♥ Personality        │ [Default] [Guided] [Advanced] │  │
│  ♫ Voice              ╰───────────────────────────────╯  │
│  ◈ Memory                                                │
│  ◉ Vision             ╭───────────────────────────────╮  │
│  ▧ Image Generation   │ Conversation style            │  │
│  ◇ Local Engines      │                               │  │
│  ▤ Avatar             │ Warmth       ━━━━━━━●━━  75%  │  │
│  ▣ Desktop            │ Playfulness  ━━━━━●━━━━  50%  │  │
│  ⓘ About              ╰───────────────────────────────╯  │
│                                                          │
│  v0.1.21                    [Cancel]   [Save changes]    │
└──────────────────────────────────────────────────────────┘
```

- Use proper vector icons in the implementation.
- Make settings searchable across categories.
- Group advanced options into expandable sections.
- Keep Save and Cancel accessible through a fixed footer.
- Preserve unsaved drafts when switching categories.
- Support English and Indonesian throughout.
- Preserve existing settings fields and behavior.

## 3. Local Engines redesign

Replace the current technical form with an engine management interface.

```text
Local Engines
Manage your offline AI components.

╭──────────────────────────────────────────────────╮
│  Model storage                              Edit │
│  D:\Amika-Models                                 │
│  ━━━━━━━━━━━━━━━━━━━━━━━━━━━░░░░░░               │
│  71.8 GiB available                              │
╰──────────────────────────────────────────────────╯

╭──────────────────────────────────────────────────╮
│  sd.cpp                           Not installed  │
│  Lightweight local image generation              │
│                                                  │
│  Backend       [ Automatic                    ▾] │
│  Download      11.3 GiB                          │
│  Required      34.4 GiB                          │
│                                                  │
│  ▸ Component details                             │
│  ▸ View licenses (3)                             │
│                                                  │
│  ☐ I accept all applicable licenses             │
│  ☐ I approve downloading these components       │
│                                                  │
│                         [ Download & Install ]   │
╰──────────────────────────────────────────────────╯

╭──────────────────────────────────────────────────╮
│  ComfyUI                          Not installed  │
│  Advanced local image generation                 │
│  16.1 GiB download                    [ Set up ] │
╰──────────────────────────────────────────────────╯

╭──────────────────────────────────────────────────╮
│  BGE Memory                         Unavailable  │
│  Local semantic memory                           │
╰──────────────────────────────────────────────────╯
```

### Simplified license acceptance

- Replace individual license checkboxes with **one acceptance checkbox per engine plan**.
- Keep all 42 ComfyUI license entries accessible in a collapsible, read-only list.
- Display license names, source links, and available bundled terms.
- Keep download consent separate.
- Submit every exact license key to the existing validation backend when accepted.
- Reset both checkboxes whenever the reviewed plan changes.
- Never preselect consent.

### Download experience

```text
╭──────────────────────────────────────────────────╮
│  Downloading ComfyUI                       64%   │
│                                                  │
│  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━░░░░░░░░░░░░░░     │
│                                                  │
│  10.3 / 16.1 GiB       24.8 MB/s      04:12 left │
│  Downloading Qwen Image model                    │
│                                                  │
│                              [ Pause ] [Cancel] │
╰──────────────────────────────────────────────────╯
```

- Show aggregate progress, current file, transfer speed and estimated remaining time.
- Distinguish downloading, verifying, extracting, installing and completed states.
- Implement pause through the existing cancellation and verified resume mechanism.
- Preserve partial downloads and existing integrity checks.
- Show actionable errors for insufficient space, interrupted downloads and checksum failures.
- Move technical hashes and diagnostic information into expandable details.
- Display **Verify files**, **Resume**, or **Retry** according to actual installation state.

## 4. Fix component installation

Change the current installer behavior so selected components receive a dedicated installation step before Finish.

```text
Launch Amika Installer
          ↓
Select Components
          ↓
Choose Model Storage
          ↓
Install Amika Core
          ↓
Open Component Setup Automatically
          ↓
Review Licenses & Approve Downloads
          ↓
Download from Cloudflare R2
          ↓
Verify & Install Components
          ↓
Installation Summary
          ↓
Finish & Launch Amika
```

### Implementation

- Update `packaging/amika.iss` to launch component setup automatically for interactive optional selections.
- Remove dependency on the optional Finish-page launch checkbox.
- Introduce a dedicated installer-only launcher mode that exits after component review instead of opening the main application.
- Make Inno Setup wait for that process and distinguish successful, skipped, incomplete and failed installation outcomes.
- Display per-engine results in the component setup summary.
- Preserve the existing pending-selection handoff for recovery.
- Show an explicit error and recovery instructions if the handoff cannot be written or read.
- Keep core-only installation available.
- Hide BGE from selectable installer components until its catalog is ready. Keep its unavailable status visible in Settings.
- Preserve anonymous R2 downloads, explicit consent, SHA-256 verification and hardware checks.

### Supported components

| Component | Download | Required free space |
|---|---:|---:|
| Amika Core | Bundled | Calculated by installer |
| sd.cpp Vulkan | 11.3 GiB | 34.4 GiB |
| sd.cpp CUDA 12 | 12.1 GiB | 39.3 GiB |
| ComfyUI + GGUF | 16.1 GiB | 54.4 GiB |
| BGE Memory | Unavailable | Pending catalog |

Calculate disk requirements using the existing engine planner and account for verified shared files.

## 5. Implementation and verification

| Task | Deliverable |
|---|---|
| 1 | Shared theme, typography, icons and reusable controls |
| 2 | Modern Settings sidebar and navigation |
| 3 | Redesign existing Settings categories |
| 4 | Modern Local Engines cards and storage selector |
| 5 | Single license acceptance checkbox |
| 6 | Download progress, speed, ETA and resume controls |
| 7 | Automatic installer component handoff |
| 8 | Installation results and error recovery |
| 9 | UI regression tests and visual inspection |
| 10 | Version bump, packaging and installer verification |

### Acceptance criteria

- [ ] Settings has consistent modern styling across all categories.
- [ ] Light and dark themes work correctly.
- [ ] No clipped controls at 100%, 125%, 150% or 200% Windows scaling.
- [ ] Existing settings and credentials remain compatible.
- [ ] ComfyUI requires only one license checkbox and one download consent checkbox.
- [ ] Selecting components automatically opens Component Setup before Finish.
- [ ] Downloads cannot begin without explicit approval.
- [ ] Interrupted downloads resume safely.
- [ ] Installation success requires verified files and receipts.
- [ ] Core-only installation remains functional.
- [ ] All regression tests, Ruff, bundle checks and codec audits pass.
- [ ] Source and packaged engine diagnostics match.
- [ ] Real installation and GPU testing are recorded separately from fixture tests.

### Final deliverables

- **Version:** `0.1.21`
- **Installer:** `Amika Prototype Setup 0.1.21.exe`
- **Output:** `.local/prototype-0.1.21/`
- Updated `STATUS.md` and engine documentation.
- Settings screenshots in both themes.
- Installer SHA-256 and verification report.

**Design default:** Modern, minimal, soft lavender, Windows-native, with simplified controls suitable for nontechnical users. No Electron, WebView, or additional frontend framework.
