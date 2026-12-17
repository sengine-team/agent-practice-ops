---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-15
---

# Leader rotation

Rotate a standing leader after its checkpoint has been written. The existing desk
remains available until Agent Ops verifies its replacement.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-15
- **Read when:** rotating a standing leader or inspecting a failed replacement.
- **Search terms:** oversee rotate, leader Stop, handoff pane, explicit provider, quota,
  previous engine, switch margin.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.rotate-standing-leader` | Rotate on the timer or after a checkpoint. | human, llm | cli, tui, hook |
| `feat.rotate-with-provider` | Request a specific replacement provider. | human, llm | cli |

## How to get to it

The `agent-oversee-rotate.timer` runs `agent-ops oversee --rotate` every five
minutes with up to 30 seconds of random delay. It can pick up a completed
checkpoint as soon as the nudged leader is idle or done. A desk idle for two
hours with open work gets a checkpoint request. A working desk can get one
after four hours or at 150,000 context tokens. An idle desk can also get a
request at the context threshold. An idle desk with no work, checkpoint, or
context nudge due stays in place. Agent Ops defers
nudge delivery until Herdr can verify that a wake will leave owner input intact.
A division leader's Stop hook can also queue rotation for its own pane once the
checkpoint is ready.

## Driving it

1. Check the current leader pane and ask the designated author to write the rotation
   handoff. A working leader stays in place while its handoff is pending.
2. Target the existing pane using
   `agent-ops oversee DIVISION --rotate --handoff-pane PANE --kind codex`.
   If the pane has no saved request, omit `--kind` to use normal provider selection.
   An explicit provider takes precedence over a temporary quota override.
3. Check that the new leader is ready in Herdr and recovers the checkpoint. If the
   explicit Codex start encounters hook review, inspect the reported blocker. The
   replacement pane closes and the old leader and handoff remain available.

## Which engine the replacement uses

Rotation picks the replacement's engine in this order:

1. An explicit `--kind` (and optional `--model`), or the request saved for that pane.
2. An active `agent-quota` override for Antigravity, Claude, or Codex.
3. The division's `kind` or the `[desks]` pin in `~/.config/agent-ops/config.toml`.
4. The desk's next slot in the six-model rotation. The rotation starts with the latest
   Hydrogen, Sonnet, and Terra from the local model caches, then uses Neon Low,
   Opus Low, and Sol Low. When the scheduled provider lacks quota, the selector
   checks the other providers at that tier. If selection returns no candidate,
   the desk uses Neon Low.

Standing desks exclude Grok, including old Grok desk pins. Worker dispatch has its
own quota policy.

## Gotchas

If the checkpoint is still pending, the command reports the deferral and exits with
status 1. Agent Ops records the requested provider and the time of deferral for that
leader pane. The next eligible rotation of that pane uses the saved provider.

## Verification

- `plugin/tests/test_rotation_guard.py` covers desk pin precedence, Grok exclusion,
  rotation, and the Codex hook check.
- Agent Ops checkout `a4b6b89` passed `plugin/tests/test_rotation_guard.py`.
  The early and late Codex hook-review cases both retained the checkpoint.
- The pane-bound CLI and Stop-hook replay covers requests made before and after
  checkpoint creation, including a successful retry after Codex hook review.
- The installed omarchy-main provider observed in this pass was `574ba4c`. It predates
  `f52d79c`. The checkpoint-first explicit-provider proof applies to the checkout.
