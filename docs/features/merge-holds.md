---
kind: feature
status: active
date: 2026-12-13
last_verified: 2026-12-22
actors: [human, llm]
surfaces: [cli]
---

# Hold a merge until a named authority releases it

`agent-ops tick-dispatches` and `agent-ops integrate` refuse to merge a dispatch, run or unit branch while it has an
open merge hold. A hold names its reason and who may release it. A release records who released it, so the merge can
go on.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-22
- **Read when:** a dispatch or unit stays pending with `merge hold mh-…`, a worker must ask for owner review before
  merge, or a change touches files a live `~/.config` symlink exposes.
- **Search terms:** merge hold, hold add, hold list, hold release, owner-review, do not merge, live-config, symlink,
  hot reload, tick-dispatches, integrate, commit SHA, protected-config, path-churn.
- **Relates to:** [Offload dispatch](offload-dispatch.md) for the gate brief, and [worker run
  reconciliation](worker-run-reconciliation.md).

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.merge-hold-cli` | Add, list, release, or retier a hold keyed by dispatch id, run id, or branch name. | human, llm | cli |
| `feat.merge-hold-brief` | A worker puts `hold: owner-review` or `hold: <reason>` in a brief, and integration stores it as a hold. | llm | cli |
| `feat.merge-hold-live-config` | Integration holds a diff that touches a repo path a symlink under `~/.config` points into. | llm | cli |
| `feat.merge-hold-protected-config` | A single dispatch merge holds a diff that touches a protected verification path until a lead releases it. | llm | cli |
| `feat.merge-hold-path-churn` | A single dispatch merge holds a diff that touches a path with two or more conflict records in seven days until a lead releases it. | llm | cli |

## How to get to it

- `agent-ops hold add KEY --reason TEXT --authority owner|lead` stores a hold. KEY is a dispatch id such as
  `d-20261213-2218-f950`, a run id, or a branch name such as `dispatch/d-…` or `run/<id>/<unit>`. There is no
  default authority; a command without `--authority` is refused.
- `agent-ops dispatch REPO TASK --hold REASON` stores a lead-authority hold on the new dispatch ID before the worker
  starts. Use it for build dispatches and offloaded release dispatches that return a branch. A queued dispatch
  carries the reason until launch. If Agent Ops cannot save the hold, the worker does not start.
- `agent-ops hold list [--all] [--json]` shows open holds, or every hold with `--all`.
- `agent-ops hold release ID [--note TEXT]` records the release. Release an `owner` hold from a plain terminal, or
  with `--owner-said` as described below. A
  dispatched worker cannot release a `lead` hold. The release records the caller, for example `lead practice:ovr`,
  `staff oversee`, `session <id>`, or `owner`.

- `agent-ops hold retier ID --authority owner|lead --reason TEXT` corrects a mistaken authority. It releases the
  original record, noting the caller, the time and the reason, and files a replacement hold. It needs what releasing
  the current authority needs, except that it has no `--owner-said`, so lowering an `owner` hold needs a shell with no
  agent or run markers. That check reads environment variables and has the limit described under
  [Acting on the owner's direction](#acting-on-the-owners-direction): `env -u` can remove them.

## Acting on the owner's direction

When the owner tells an interactive agent session to do something that a role check refuses, the session passes
`--owner-said "<the owner's words>"`. These commands accept it:

- `hold release` and `integrator reset`
- `handoff done`, `handoff ack` and `handoff reconcile-ready`
- `decisions qualify`, `local`, `answer`, `table`, `reopen` and `withdraw`

The record names `session <id>` as the actor, never the owner, a lead or `oversee`. It keeps the quoted words in an
`owner-directed` event, shown by `agent-ops events`. A command that changes nothing logs no event. Hold notes and
withdrawal, answer and local-disposition receipts keep the words too. An answer's receipt keeps tier `owner`, because
the answer is the owner's. A local disposition keeps the tier of its class.

Only interactive Claude Code and Codex sessions are accepted. Grok and Antigravity set a session ID in headless runs
too and give no sign that tells the two apart. A Claude session needs an interactive entrypoint. A Codex thread needs
a session file showing it started in the terminal UI, and no `codex exec` process above the shell.

The option is also refused for blank text, dispatched and unit workers, declared runs, unattended sessions, sessions
bound to a run that has not ended, and sessions whose state file cannot be read. Inside Herdr the live pane is checked
as well. A pane in an `oversee`, leader or worker workspace, or one running a named desk agent, is refused even without
the desk's environment variables. A failed lookup is refused too. This is an audit trail, not a security boundary. The
words are the session's own claim.

The store is `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/merge-holds.json`. Released holds stay in it.

## Driving it

1. A worker that needs review before merge writes a line or sentence `hold: owner-review` in its brief, for example
   `gate: pass. hold: owner-review`. `hold: none` is ignored. A reason that contains `owner` needs the owner; any
   other reason needs a lead.
2. When `tick-dispatches` reaches a dispatch that passed its gate brief and its clean-checkout checks, it reads every
   worker brief for the dispatch id and stores each `hold:` reason once per brief. `integrate` does the same for the
   run id before each unit merge.
3. The merge waits while any hold for the dispatch id or branch, or for the run id or unit branch, is open.
   `tick-dispatches` prints `Dispatch <id>: merge hold mh-… (reason); owner releases it with agent-ops hold release
   mh-…`. `integrate` reports the unit as `waiting` with the same text, and units that need it wait too. A held unit
   does not stop the queue for other units.
4. With no open hold, integration lists the symlinks under `${XDG_CONFIG_HOME:-$HOME/.config}` that point into the
   main checkout, matched by inode so `/srv/work` and `/srv/workspace` paths agree. If the diff touches a path under
   one of them, it opens an owner `live-config` hold that names the paths and links. Merging would put those files
   live before anyone installs them. A diff Git cannot list counts as touching every such path.
5. A single `tick-dispatches` merge also reads the deciding `gate: pass` brief for a line `commit: <full SHA>`. The
   SHA must be the branch tip, 40 to 64 hex digits. A missing SHA, a short SHA, or any other SHA leaves the dispatch
   pending and does not merge. An open blocker or decision outranks that gate pass. A resolved blocker or decision
   does not. The same merge opens a lead `protected-config` hold when the diff touches a path `config_guard` denies,
   including `justfile`, `agent-verify.toml`, `agent-practice-sprawl.toml`, `sprawl.toml`, and the other verification
   inputs. Each later tick sets that open hold's detail to the denied paths in the current tip before a missing gate
   brief, an open decision, or a SHA mismatch can leave it stale. When Git cannot list the diff, an open hold keeps
   its stored detail and the merge stays pending. If no hold exists yet, no hold is written. A released
   `protected-config` hold is not opened again for that dispatch. Unit integration already blocks those paths as out
   of scope. The same merge opens a lead `path-churn` hold when the diff touches a path named in two or more other
   dispatch conflict records for that repo created in the last seven days. One recent conflict, or a conflict older
   than seven days, does not hold the merge. Each later tick sets that open hold's detail to the hot paths in the
   current tip, including an empty list when the diff no longer touches one, before a missing gate brief, an open
   decision, or a SHA mismatch can leave it stale. A released `path-churn` hold is not opened again for that
   dispatch. When Git cannot list the diff, an open `path-churn` hold keeps its stored detail and stays pending, and
   no new hold is written.
6. After release, the next tick can reconsider the merge. When the target branch has an `agent-ops-verification.toml`
   policy, both `tick-dispatches` and `integrate` check scoped merge evidence in scratch before landing. A hold or
   failed check still blocks the merge. A released `live-config` hold covers later diffs for the same keys.

An unreadable `merge-holds.json` refuses every merge and every `hold` command until it is fixed or removed.

## Gotchas

The owner check reads environment variables: the session, run and dispatch variables, and the markers Claude Code,
Codex, Grok and Antigravity set. It stops an honest agent session, not one that clears its own environment, for
example with `env -u`. The `live-config` check applies to `integrate` as well, though a run's integration branch only goes live
once it lands on the checked-out branch.

## Verification

- `plugin/tests/test_merge_holds.py` covers brief parsing, a brief hold refusing a merge until the owner releases it
  from a plain terminal, a CLI hold by branch released by a lead and refused for a worker, a `live-config` hold from
  a symlinked plugin folder, a diff no symlink exposes merging, an unreadable store refusing, and idempotent adds.
- `plugin/tests/test_integrate.py::test_merge_hold_keeps_unit_and_dependents_waiting_until_released` covers `integrate`.
- `plugin/tests/test_merge_holds.py` checks that dispatch saves its hold before starting the worker and that the
  release names the lead's desk. `plugin/tests/test_dispatch_queue.py` checks that the hold reason survives queueing.
- A live hold on an owner-reviewed dispatch through the systemd tick is Unrun (external side effect).
- `plugin/tests/test_dispatch_worktree.py::test_repeated_plan_conflict_holds_the_next_merge` covers the path-churn
  hold. One recent conflict still merges. A second recent conflict on the same plan holds the next edit, and a lead
  release lets that edit land. `test_repeated_conflict_paths_ignore_old_and_self` covers the seven-day window and the
  current dispatch.
