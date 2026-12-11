---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli]
---

# Check the installer in a disposable environment

Run the installer against temporary host configurations to check installation, repeat installation and failure handling.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Search terms:** just smoke, host installation, command conflict, snapshot.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.replay-installer` | Exercise installation and repeat installation across supported hosts. | human, llm | cli |
| `feat.check-install-refusal` | Check that conflicts and a changed snapshot stop installation. | human, llm | cli |

## How to get to it

Run `TMPDIR=/var/tmp just smoke` from the repository root. The fixture provides Claude, Codex, Grok and Antigravity host commands.

## Driving it

1. Check the final exit status. Zero means all assertions passed, including the refusal cases.
2. The replay checks the installed command link and exercises it. Reinstalling Codex preserves its trusted hook file.
3. The replay places an existing command at the destination and later changes a snapshot. It checks that the installer refuses both cases.

## Gotchas

Expected refusal messages appear during a passing run. The installer reads the committed revision. Commit installer changes before testing them through the snapshot.

## Verification

The temporary installer fixture passed with the committed checkout. Real host registration is Unrun (external side-effect).
