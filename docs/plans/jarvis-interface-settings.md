# Jarvis interface and settings redesign

## Context

Jarvis is a local personal assistant with a FastAPI web interface wrapped by Electron. The existing interface is a large HTML/CSS/JavaScript string embedded in src/jarvis/interfaces/webui.py. The goal is a complete, cohesive redesign of the user-facing interface and settings while retaining the existing assistant capabilities.

## Global constraints

- Keep the current chat, SSE events, confirmations, stop/reset, voice transcription, model preset and hot-switch behavior working through existing API contracts.
- Keep interface assets available in the built Python wheel and from both Electron and browser launches.
- Keep user-visible controls understandable, keyboard accessible, responsive, and respectful of reduced-motion preferences.
- Never return an API key to frontend clients. Preserve an existing key when the user saves model settings without entering a replacement.
- Validate persisted settings and ignore unknown fields. Do not log or expose secrets.
- Treat remote/tool output as untrusted and preserve existing output escaping in the UI.
- Do not change agent/core tool semantics or connector behavior as part of this interface task.

## Design direction

Design Jarvis as a calm private operator console rather than a holographic dashboard. Use a deep blue-gray canvas (#10191D), warm paper (#F1EFE6), muted slate (#72818A), mint signal (#82D6BE), and restrained signal orange (#E98558). Use Bahnschrift for display, Segoe UI for body text, and Cascadia Code for technical labels with system fallbacks. Keep the chat as the primary surface and organize status/actions in a compact rail. Settings should use clear named groups and direct controls for model and voice. The signature is a small amber telemetry mark paired with a visible, plain-language connection state. Avoid diffuse animated glows and decorative metrics.

## Preflight scan

| Task pair | Shared files/interfaces | What one produces and the next consumes | Finding |
| --- | --- | --- | --- |
| Task 1 and Task 2 | webui.py, /, /static/* | Task 1 defines file-backed static serving; Task 2 supplies assets under the agreed directory and keeps route contracts. | Compatible; run sequentially. |
| Task 1 and Task 3 | webui.py, settings/model routes | Task 1 moves only root/static asset serving; Task 3 changes settings/model behavior. | Compatible; run sequentially. |
| Task 2 and Task 3 | browser API contracts | Task 2 consumes existing /api/settings and /api/model; Task 3 strengthens responses and input validation without removing fields used by the UI. | Compatible; run sequentially. |
| Task 1 | New static directory and package configuration | Static assets must be included in wheel and served through FastAPI. | Self-consistent. |
| Task 2 | HTML, CSS, JavaScript, Electron loading screen | Full UI uses current API endpoints; settings remain compatible with subsequent safe API changes. | Self-consistent. |
| Task 3 | settings/model API and tests | Validate allow-listed settings, avoid secret disclosure, preserve blank-key behavior. | Self-consistent. |

## Rulings

Ruling: Interpret “re code all program interface and settings” as a full UI and settings redesign while preserving the assistant's existing capabilities and API behavior. This keeps scope concrete and avoids unrequested changes to agent and connector internals. If wrong, the cost is that deeper backend feature changes remain outside this redesign.

Ruling: Use a local Git worktree based on master and do not include the user's pre-existing uncommitted changes from the original checkout. This preserves their current Gmail/model edits and avoids implementation on master. If wrong, the cost is that the final branch needs to be integrated into D:/Jarvis- after review.

## Task 1: Extract frontend assets and preserve packaging

Move the embedded HTML/CSS/JavaScript interface from webui.py into package-owned static HTML, CSS, and JavaScript files. Update FastAPI to serve the index and static assets with correct content types and safe fixed paths. Configure wheel packaging so assets are present in installed builds. Preserve all existing API routes and behavior. Add meaningful tests for index/asset serving and a wheel-content check or equivalent packaging validation.

## Task 2: Redesign the complete user interface

Rebuild the application interface with the design direction above. Include the welcome state, conversation, tool activity, confirmation cards, model/service status, chat composer, voice recording flow, stop/reset actions, and complete model/voice settings. Make layouts adapt to narrow windows, add clear focus states and labels, support Escape and backdrop dismissal for settings, and honor reduced motion. Keep all existing endpoint contracts. Restyle the Electron loading page to match the new identity and report useful startup state without adding a framework dependency. Validate JavaScript syntax and run applicable frontend/backend smoke checks.

## Task 3: Harden settings and model persistence

Validate known settings types and ranges before saving, discard unknown keys, keep defaults for invalid stored values, and prevent API-key disclosure in settings responses. Preserve an existing saved API key when a model switch omits or submits an empty replacement key. Ensure model status reflects a successful hot switch. Add focused tests for validation, defaults, secret redaction, and key preservation, then run the relevant suite.
