---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-11
---

# Worker run reconciliation

Use explicit run status to tell whether finished units are awaiting landing or
whether the next tick can close the run.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Read when:** a finite run has finished its units and still appears open.
- **Search terms:** run completion, awaiting landing, merged claim, reconciliation.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.inspect-run-landing` | Read run progress and landing status. | human, llm | cli |
| `feat.reconcile-finished-run` | Confirm that a tick closes a finished and landed run. | llm | cli, hook |
| `feat.reconcile-external-landing` | Record an approved unit that landed directly on the primary branch. | human, llm | cli |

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

## Record a unit that landed separately

Use `agent-ops reconcile-landing RUN UNIT COMMIT --receipt BRIEF` after the unit
has landed on the branch checked out in the primary workspace. Pass a commit ID
of at least seven hexadecimal characters and the ID of a brief that records a
passing gate. Reconcile dependencies first.

A new receipt includes a line in this form, with the full commit ID and the
passing `just ci` result.

```text
Gate passed for RUN/UNIT at FULL_COMMIT_ID: just ci
```

Historical grouped receipts are also accepted when they name the repository and
branch, report that `just ci` passed at each merge, and list the commit by ID.
Use a receipt that names the run and unit if approved units share module scope.

The command checks the approved plan, the commit's ancestry and scope, and the
receipt before it writes one ledger row. Repeat the same call to confirm the row.
Status counts the landing while the recorded branch contains that commit and the
plan approval still matches.

The first recorded external landing pauses automatic ticks and the regular
integration queue for the run. Continue reconciling approved units on the
same target branch. When status shows all work complete, the run awaits a manual
`agent-ops end RUN`.

## Gotchas

An open-ended backlog plan keeps running when its current units finish.
An active claim on an unfinished or unmerged unit can hold the run open.
If Herdr reports a claim's worker as `done` or `idle`, tick releases the
unfinished unit's claim and can start a replacement in the same worktree.
Any existing commits and working changes stay in that worktree. If Herdr
cannot report the worker's status, tick keeps the claim. A turn ending
does not renew the claim. Tool calls and new prompts can renew it.

## Temporarily use Codex for workers

Write a timezone-aware ISO 8601 cutoff to `worker-codex-until` in the Agent Ops
state directory, usually `~/.local/state/agent-ops/`. Until that instant, unpinned worker
dispatch, run spawning, and tick use Codex (an explicit non-Codex `--kind` overrides the temporary pin). The default model is `gpt-6.2-sol`.
Agent Ops keeps exact Codex model pins and reports quota or hook trust failures
without starting another provider. Remove the file to end the rule early.
The cutoff applies to worker launches and leaves standing leader rotation to
its existing policy.

## Verification

- The regression `plugin/tests/test_dispatch.py::test_tick_reconciles_unexpired_claim`
  uses simulated Herdr statuses to verify early release, refill and the idle
  signal when a consult blocks the next step.

- The disposable Git replay
  `plugin/tests/test_dispatch.py::test_tick_waits_for_writable_work_to_land`
  checks the human and JSON status before landing, the JSON status after landing,
  and the ended state after a tick. It keeps the merged claim in the fixture.
- The fixture passed on omarchy-main with the installed Agent Ops `574ba4c` and
  with checkout `a4b6b89`. Both showed the same three status transitions in this
  replay. Landing a user's integration branch remains a separate operator action.

- A private copy of Colony run `r-20261210-1542-1126` reached four of four merged
  after reconciling `0e74162` and `65b3a71` against receipt
  `b-20261211-0053-119e`. The replay rejected a swapped unit and a commit
  outside the target branch. Repeating both valid calls kept one row per unit
  and left the copied run open.
