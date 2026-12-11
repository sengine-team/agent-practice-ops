---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-10
---

# Leader rotation

Rotate a standing leader after its checkpoint has been written. The existing desk
remains available until Agent Ops verifies its replacement.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-10
- **Read when:** rotating a standing leader or inspecting a failed replacement.
- **Search terms:** oversee rotate, leader Stop, handoff pane, explicit provider, quota.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.rotate-standing-leader` | Rotate on the timer or after a checkpoint. | human, llm | cli, tui, hook |
| `feat.rotate-with-provider` | Request a specific replacement provider. | human, llm | cli |

## How to get to it

The `agent-oversee-rotate.timer` runs `agent-ops oversee --rotate` every two hours
with up to two minutes of jitter. The scheduled check can rotate an idle leader
after two hours and nudge a working leader after four hours.
The standing leader's Stop hook can also queue rotation for its own pane once the
checkpoint is ready.

## Driving it

1. Check the current leader pane and ask the designated author to write the rotation
   handoff. A working leader stays in place while its handoff is pending.
2. With a ready checkpoint, target the existing pane using
   `agent-ops oversee DIVISION --rotate --handoff-pane PANE --kind codex`.
   Omit `--kind` to let the normal provider selection apply. The checkout prioritizes
   an explicit provider over a temporary quota override when this path starts.
3. Check that the new leader is ready in Herdr and recovers the checkpoint. If the
   explicit Codex start encounters hook review, inspect the reported blocker. The
   replacement pane closes and the old leader and handoff remain available.

## Gotchas

**Deferred explicit-provider intent is pending.** In the December 10 replay, an
explicit Codex request made before the handoff returned with no text. The later Stop
rotation selected Claude. Use the checkpoint-first sequence for a specific provider.
The pane-bound replay records the open case under receipt `b-20261211-0343-d623`.

## Verification

- Agent Ops checkout `a4b6b89` passed `plugin/tests/test_rotation_guard.py`.
  The early and late Codex hook-review cases both retained the checkpoint.
- The installed omarchy-main provider observed in this pass was `574ba4c`. It predates
  `f52d79c`. The checkpoint-first explicit-provider proof applies to the checkout.
