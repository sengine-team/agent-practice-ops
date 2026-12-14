---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli, tui]
---

# Verify Grok startup, folder trust, and dispatch delivery

Settle a newly launched Grok pane to its visible empty composer, auto-approve one verified current-directory trust prompt, and confirm the initial dispatch prompt landed.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Read when:** dispatching a Grok worker or diagnosing a Grok pane stuck on startup or prompt delivery.
- **Search terms:** Grok startup, folder trust, visible composer, dispatch delivery, grok_startup.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.approve-grok-folder-trust` | Auto-confirm one verified current-directory trust prompt and wait for an empty composer. | llm | cli, tui |
| `feat.verify-grok-dispatch` | Confirm that the initial dispatch prompt appears in Grok's visible pane before reporting delivery. | llm | cli, tui |

## How to get to it

Dispatch or spawn a Grok worker with `agent-ops dispatch REPO "TASK" --kind grok` or `agent-ops spawn`. Agent Ops runs verified startup and prompt delivery automatically through Herdr.

## Driving it

1. After launching Grok in Herdr, Agent Ops polls visible screen frames within a bounded deadline that survives stalled reads.
2. When Grok shows a recognized current-directory trust dialog and trust approval is enabled, Agent Ops sends the trust confirmation key once and keeps polling until the empty composer appears. A live dialog may also show the folder path, the security warning, and the Grok Build version footer.
3. If the screen shows hook review or another unsafe dialog marker, or if the composer already contains prompt text, Agent Ops stops waiting and leaves the pane unready.
4. Once ready, Agent Ops sends the initial prompt pointer and verifies submission against the visible screen, retrying transient read errors.

## Gotchas

Partial or obsolete trust text never triggers key confirmation. Extra leftover text after the dialog, other than the version footer, also blocks confirmation. Setting trust approval off leaves a pane waiting on the prompt instead of sending keys.

## Verification

- Commits `1b583f7` and `48c0e43` added Grok composer verification and verified folder-trust startup polling.
- Isolated screen and delivery replays passed in `plugin/tests/test_grok_startup.py` and `plugin/tests/test_grok_prompt.py`. `plugin/tests/test_offload.py` covers a remote Grok launch whose visible screen is the live trust layout with path, warning, and version footer. Live Herdr Grok launches are Unrun (external side-effect).
