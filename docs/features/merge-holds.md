---
kind: feature
status: active
date: 2026-12-13
last_verified: 2026-12-13
actors: [human, llm]
surfaces: [cli]
---

# Hold a merge until a named authority releases it

`agent-ops tick-dispatches` and `agent-ops integrate` refuse to merge a dispatch, run or unit branch while it has an open merge hold. A hold names its reason and who may release it. A release records who released it, so the merge can go on.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-13
- **Read when:** a dispatch or unit stays pending with `merge hold mh-…`, a worker must ask for owner review before merge, or a change touches files a live `~/.config` symlink exposes.
- **Search terms:** merge hold, hold add, hold list, hold release, owner-review, do not merge, live-config, symlink, hot reload, tick-dispatches, integrate.
- **Relates to:** [Offload dispatch](offload-dispatch.md) for the gate brief, and [worker run reconciliation](worker-run-reconciliation.md).

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.merge-hold-cli` | Add, list, or release a hold keyed by dispatch id, run id, or branch name. | human, llm | cli |
| `feat.merge-hold-brief` | A worker puts `hold: owner-review` or `hold: <reason>` in a brief, and integration stores it as a hold. | llm | cli |
| `feat.merge-hold-live-config` | Integration holds a diff that touches a repo path a symlink under `~/.config` points into. | llm | cli |

## How to get to it

- `agent-ops hold add KEY --reason TEXT [--authority owner|lead]` stores a hold. KEY is a dispatch id such as `d-20261213-2218-f950`, a run id, or a branch name such as `dispatch/d-…` or `run/<id>/<unit>`. The authority defaults to `owner`.
- `agent-ops dispatch REPO TASK --hold REASON` stores a lead-authority hold on the new dispatch ID before the worker starts. Use it for build dispatches and offloaded release dispatches that return a branch. A queued dispatch carries the reason until launch. If Agent Ops cannot save the hold, the worker does not start.
- `agent-ops hold list [--all] [--json]` shows open holds, or every hold with `--all`.
- `agent-ops hold release ID [--note TEXT]` records the release. Release an `owner` hold from a plain terminal. A dispatched worker cannot release a `lead` hold. The release records the caller, for example `lead practice:ovr`, `staff oversee`, `session <id>`, or `owner`.

The store is `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/merge-holds.json`. Released holds stay in it.

## Driving it

1. A worker that needs review before merge writes a line or sentence `hold: owner-review` in its brief, for example `gate: pass. hold: owner-review`. `hold: none` is ignored. A reason that contains `owner` needs the owner; any other reason needs a lead.
2. When `tick-dispatches` reaches a dispatch that passed its gate brief and its clean-checkout checks, it reads every worker brief for the dispatch id and stores each `hold:` reason once per brief. `integrate` does the same for the run id before each unit merge.
3. The merge waits while any hold for the dispatch id or branch, or for the run id or unit branch, is open. `tick-dispatches` prints `Dispatch <id>: merge hold mh-… (reason); owner releases it with agent-ops hold release mh-…`. `integrate` reports the unit as `waiting` with the same text, and units that need it wait too. A held unit does not stop the queue for other units.
4. With no open hold, integration lists the symlinks under `${XDG_CONFIG_HOME:-$HOME/.config}` that point into the main checkout, matched by inode so `/mnt/work` and `/mnt/workspace` paths agree. If the diff touches a path under one of them, it opens an owner `live-config` hold that names the paths and links. Merging would put those files live before anyone installs them. A diff Git cannot list counts as touching every such path.
5. After a release, the next tick merges. A released `live-config` hold covers later diffs for the same keys.

An unreadable `merge-holds.json` refuses every merge and every `hold` command until it is fixed or removed.

## Gotchas

The owner check reads environment variables. It stops an honest agent session, not one that clears its own environment. The `live-config` check applies to `integrate` as well, though a run's integration branch only goes live once it lands on the checked-out branch.

## Verification

- `plugin/tests/test_merge_holds.py` covers brief parsing, a brief hold refusing a merge until the owner releases it from a plain terminal, a CLI hold by branch released by a lead and refused for a worker, a `live-config` hold from a symlinked plugin folder, a diff no symlink exposes merging, an unreadable store refusing, and idempotent adds.
- `plugin/tests/test_integrate.py::test_merge_hold_keeps_unit_and_dependents_waiting_until_released` covers `integrate`.
- `plugin/tests/test_merge_holds.py` checks that dispatch saves its hold before starting the worker and that the release names the lead's desk. `plugin/tests/test_dispatch_queue.py` checks that the hold reason survives queueing.
- A live hold on an owner-reviewed dispatch through the systemd tick is Unrun (external side effect).
