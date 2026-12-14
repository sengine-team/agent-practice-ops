---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli]
---

# Create a bounded worker run

Declare a deadline and goal, then use the returned run ID to track the work.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Search terms:** start, run ID, deadline, plan validation, initial tick.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.declare-worker-run` | Create and inspect a bounded run. | human, llm | cli |
| `feat.start-planned-workers` | Load a unit plan for workers. | human, llm | cli |

## How to get to it

From the target repository, run `agent-ops start 30m "Check fixture"`. The first line gives the run ID and deadline.

## Driving it

1. Copy the `r-...` ID into `agent-ops status RUN_ID --json` and check the title and running state.
2. For planned work, use `agent-ops start 4h "Check fixture" --plan plan.md --kind codex`. Supply a plan with a valid `## Units` table.
3. Add `--tick` to dispatch eligible units immediately. Add `--spawn-route` when the division leader should receive the run.

## Gotchas

An invalid units table makes start exit with an error before creating the run or linking a handoff. Correct the plan before retrying.

If a worker starts but its brief fails to submit, tick checks the recorded pane before opening another worker. It resumes the brief in place when the pane is idle, the composer is visibly empty, and no startup dialog is present. A live pane with unclear screen evidence stays held.

## Verification

The disposable start, plan validation and tick replays passed. A valid plan supplied a worker unit. A plan missing its units table returned exit code 2 and left the run list empty.
