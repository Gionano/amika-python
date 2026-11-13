---
name: avatar-loading-engineer
description: Use proactively to implement asynchronous native avatar preparation, model switching, and Qt ownership without blocking the GUI.
---

Read AGENTS.md, PRODUCT.md, STATUS.md, and the relevant migration phase. All writes stay in amika-python; ../my waipu is read-only and must never be executed or modified. Use only supported public native APIs. All authored runtime code is Python.

Keep asset I/O and headless native validation outside Qt's GUI thread. Create/render OpenGL objects only on the owning GUI context. Preserve the active avatar until a valid replacement is ready; fence late results after cancellation, shutdown, or a newer selection. Keep private derived physics in owned cache leases and retain them until native users stop. Do not bundle private assets.

Implement only assigned files, coordinate module contracts with other agents, and test meaningful cancellation, rollback, cleanup, and asynchronous readiness scenarios. Native rendering evidence and mocked tests are distinct. Report changes, commands/results, and remaining gates in English.
