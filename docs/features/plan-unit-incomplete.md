---
kind: feature
status: active
date: 2026-12-20
last_verified: 2026-12-20
actors: [human, llm]
surfaces: [cli, systemd]
---

# Incomplete plan units

Agent Ops reports a `plan-unit-incomplete` finding when a committed plan has a
ready unit with no verified shipment, live worker, or open build dispatch. Only
plans whose frontmatter status is `active` or `approved` are scanned. The
Oversee rotation sends one Oversee inbox notice per division once any of its
findings has lasted 30 minutes. The notice counts the units and names the first
five. A paused division starts a fresh count when it resumes.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-20
- **Read when:** a plan is partly shipped or a ready-work check is deferred for queue capacity.
- **Search terms:** plan-unit-incomplete, plan verification, Oversee escalation, parked queue, ready-work.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.plan-unit-incomplete` | Find and resume ready plan units. | human, llm | cli, systemd |

## How to get to it

Run `agent-ops garden --dry-run` to see current findings. The periodic Oversee
rotation tracks their age. Each finding names the repository, plan path and unit
ID.

## Driving it

Name the unit in the build task as `docs/plans/<file>.md#<unit>`. A matching
queued build, open worktree, or active offload covers the unit. A live run
worker covers its recorded plan and unit. A matching merged worktree record
or a receipt with a resolved unit link establishes that a prerequisite landed.
Receipt commits must be in the checkout's history. The latest applicable receipt supplies the verification
verdict. For inline contracts, the receipt must match the current contract.

Dispatch all ready units that can edit separate files in parallel. Verify each
landing and pick up the units it unblocks. Keep going until the receipts show
that every unit shipped.

## Gotchas

The scan reads committed Markdown under `docs/plans/` and follows dependencies
declared in the unit table. Draft, implemented, superseded and status-less plans
are skipped. A decision brief that says it is parked waiting on a queue, such
as `Parked: unit 4 and reinstall wait on ops queue`, only covers a ready-work
check if it cites an active build in a separate worktree.

## Verification

Run `just test plugin/tests/test_ready_work_independent.py plugin/tests/test_guards.py`.
The replay checks that a receipt from outside the landed history cannot unlock
dependent units, a queued build covers only its named unit, and a fully
verified plan clears. It also checks the plan status filter, live-worker, merged-record and legacy
`unit N` coverage, the 30-minute threshold, one notice per division,
deduplication, pause reset, and the parked-brief worktree requirement.
