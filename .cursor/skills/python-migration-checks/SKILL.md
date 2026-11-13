---
name: python-migration-checks
description: Verifies Amika Python migration milestones against reference behavior, native feasibility evidence, and release boundaries. Use when explicitly checking migration parity or updating acceptance status.
disable-model-invocation: true
---

# Python migration checks

1. Read the repository AGENTS.md, PRODUCT.md, STATUS.md, and docs/migration-plan.md. Keep all writes in amika-python; ../my waipu is read-only.
2. Identify the owning feature and its source modules in docs/parity.csv. Read current source behavior before relying on historical documentation.
3. Run deterministic tests with isolated repository data and fake providers. Native device/rendering and clean-machine claims need separate physical evidence.
4. Check cancellation identities, credential isolation, settings/memory formats, playback acknowledgment, monitor presence, image admission, and process ownership as applicable.
5. Update STATUS.md with commands, observed results, limitations, and the next concrete acceptance work. A prototype does not complete the migration.
6. Audit distribution assets against assets/manifest.json. Exclude credentials, dialogue, personal references, private models, developer configuration, and unapproved binaries.

Example: for a playback change, test interrupted and late callbacks, actual drain and final-pause acknowledgment; report physical speaker/AEC tests independently.
