---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-13
---

# Leader rotation

Rotate a standing leader after its checkpoint has been written. The existing desk
remains available until Agent Ops verifies its replacement.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-13
- **Read when:** rotating a standing leader or inspecting a failed replacement.
- **Search terms:** oversee rotate, leader Stop, handoff pane, explicit provider, quota,
  previous engine, switch margin.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.rotate-standing-leader` | Rotate on the timer or after a checkpoint. | human, llm | cli, tui, hook |
| `feat.rotate-with-provider` | Request a specific replacement provider. | human, llm | cli |

## How to get to it

The `agent-oversee-rotate.timer` runs `agent-ops oversee --rotate` every two hours
with up to two minutes of jitter. The scheduled check can rotate an idle leader
after two hours. Rotation reports when a nudge is due and defers automatic
delivery until Herdr can verify that a wake will leave owner input intact.
The standing leader's Stop hook can also queue rotation for its own pane once the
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

1. An explicit `--kind`, or the provider saved for that pane.
2. An active `agent-quota` override.
3. The division's `kind` in `~/.config/agent-ops/config.toml`.
4. `agent-practice-quota-select pick --task oversee`.

General Staff takes any quota pick. A division leader keeps its old engine unless one
of these is true:

- The old engine is skipped because it has no quota left.
- The pick scores at least 0.15 higher than the old engine.

A division leader also keeps its old engine when quota-select did not score that
engine. It keeps it too when the pick is Codex and Codex hooks for the leader's folder
still need review. Both kinds of leader keep the old engine when quota-select is
missing or gives no answer.

Division leaders get the narrower rule because of what happened on 2026-12-09. Two
division leaders were replaced by Codex sessions that stopped at hook review, and
their handoff notes were archived unread. The 0.15 margin also stops near-equal
scores from moving leaders between engines at every rotation. On 2026-12-13 the
scores were claude 0.86, codex 0.72, grok 0.65 and agy 0.62. With those scores a
Codex leader stays on Codex, and Grok and Antigravity leaders move to Claude.

## Gotchas

If the checkpoint is still pending, the command reports the deferral and exits with
status 1. Agent Ops records the requested provider and the time of deferral for that
leader pane. The next eligible rotation of that pane uses the saved provider.

## Verification

- `plugin/tests/test_rotation_guard.py` covers the engine order, the 0.15 margin, a
  skipped or unscored old engine and the Codex hook check.
- Agent Ops checkout `a4b6b89` passed `plugin/tests/test_rotation_guard.py`.
  The early and late Codex hook-review cases both retained the checkpoint.
- The pane-bound CLI and Stop-hook replay covers requests made before and after
  checkpoint creation, including a successful retry after Codex hook review.
- The installed omarchy-main provider observed in this pass was `574ba4c`. It predates
  `f52d79c`. The checkpoint-first explicit-provider proof applies to the checkout.
