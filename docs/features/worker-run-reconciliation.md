---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-10
---

# Worker run reconciliation

Use explicit run status to tell whether finished units are awaiting landing or
whether the next tick can close the run.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-10
- **Read when:** a finite run has finished its units and still appears open.
- **Search terms:** run completion, awaiting landing, merged claim, reconciliation.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.inspect-run-landing` | Read run progress and landing status. | human, llm | cli |
| `feat.reconcile-finished-run` | Confirm that a tick closes a finished and landed run. | llm | cli, hook |

## How to get to it

Run `agent-ops status RUN_ID` or `agent-ops status RUN_ID --json`. Keep the exact
run ID to inspect the run after it leaves the live list.

## Driving it

1. When all approved writable units have merged into the run integration branch,
   check for `complete, awaiting landing`. Confirm the integration tip is in the
   primary checkout's checked-out branch before expecting automatic closure.
2. After landing, check for `complete` and inspect any active-claim blocker.
   Claims on merged units no longer keep the run open.
3. Let the scheduled tick reconcile it, or run `agent-ops tick RUN_ID` on the
   disposable fixture. Query the same ID again and look for `ended`.

## Gotchas

An open-ended backlog plan keeps running when its current units finish.
An active claim on an unfinished or unmerged unit can hold the run open.

## Temporarily use Codex for workers

Write a timezone-aware ISO 8601 cutoff to `worker-codex-until` in the Agent Ops
state directory, usually `~/.local/state/agent-ops/`. Until that instant, worker
dispatch, run spawning and tick use Codex. The default model is `gpt-6.2-sol`.
Agent Ops keeps exact Codex model pins and reports quota or hook trust failures
without starting another provider. Remove the file to end the rule early.
The cutoff applies to worker launches and leaves standing leader rotation to
its existing policy.

## Verification

- The disposable Git replay
  `plugin/tests/test_dispatch.py::test_tick_waits_for_writable_work_to_land`
  checks the human and JSON status before landing, the JSON status after landing,
  and the ended state after a tick. It keeps the merged claim in the fixture.
- The fixture passed on omarchy-main with the installed Agent Ops `574ba4c` and
  with checkout `a4b6b89`. Both showed the same three status transitions in this
  replay. Landing a user's integration branch remains a separate operator action.
