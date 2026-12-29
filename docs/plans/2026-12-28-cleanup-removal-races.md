---
kind: plan
status: draft
created: 2026-12-28
last_verified: 2026-12-28
---

# Keep work that changes while a cleanup sweep runs

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** changing how a sweep removes a worktree, branch, record or offload
  workspace, or which locks it holds.
- **Search terms:** verification batch, stale reap, host_clean, dispatch lock,
  cleanup_guard, clean_stale_guard, briefs_readable.
- **Source:** `b-20261228-2000-79c4`, `b-20261228-2309-f339`, `b-20261228-2342-b3a4`;
  follows [pane-only retirement](2026-12-28-pane-only-worker-retirement.md).

## Goal

A sweep removes work only after it has read, under the repository's lock, that nothing
still needs it. Any unknown answer keeps the work.

## Lock order

1. The repository's dispatch lock, taken without waiting. A busy repository is skipped.
2. The merge-hold lock. The stale reaper and host cleanup hold it across a removal. The
   record close in `cleanup_gone` already did.
3. The store file lock, taken inside `finish_records`.

The worktree reaper keeps its existing hold rechecks and does not take the merge-hold lock.
Brief filing takes none of these locks, so a brief filed between the last read and the
removal is not seen.

## Changes

| Path | Change |
| --- | --- |
| Worktree reaper and branch pruning | Pending batch members count as in use. An unreadable ledger skips the repository. Reaped records are written under its lock after a fresh read. |
| Records with no worktree | A pending batch member stays open, as does every record of a repository with an unreadable ledger. |
| Stale reaper | Skips batch members. Removes only if the record, holds, briefs, fence, batch, live agents, process directories, branch, commit, files and status still match. A failed removal leaves the record open. |
| Host cleanup | Each removal and each prune reads the dispatch ledger, batch ledger, briefs and holds under the repository's lock. |
| `briefs_readable` | An entry that does not decode makes the briefs unreadable. |

A primary checkout with no `agent-ops` folder in its git directory has never had a batch
ledger, so no git call is made for it.

An open hold or brief keeps a stale worktree unless the auto-reap rule, read again under
the lock, still proves a successor or a landed branch.

Host cleanup needs the protection. It removes clean, merged workspaces, and a member of a
pending verification batch is exactly that after its merge.

## Exact write paths

- `plugin/scripts/agent_ops/cleanup_guard.py` (new)
- `plugin/scripts/agent_ops/clean_stale_guard.py` (new)
- `plugin/scripts/agent_ops/clean_archive.py`
- `plugin/scripts/agent_ops/clean_stale_reap.py`
- `plugin/scripts/agent_ops/cleanup.py`
- `plugin/scripts/agent_ops/cleanup_events.py`
- `plugin/scripts/agent_ops/cleanup_gone.py`
- `plugin/scripts/agent_ops/cleanup_worktrees.py`
- `plugin/scripts/agent_ops/host_clean.py`
- `plugin/tests/test_cleanup_guard.py` (new)
- `plugin/tests/test_clean_stale_guard.py` (new)
- `plugin/tests/test_clean_pane_refusals.py` (new)
- `plugin/tests/test_clean_stale_reap.py`: the fixtures become shared, and the fake Herdr
  answers `pane list` and `agent list`. No assertion changes.
- `agent-practice-sprawl.toml`
- `docs/plans/2026-12-28-pane-only-worker-retirement.md`: its check also runs the three
  new test files.

## Charter changes

No existing cap, exception, baseline or threshold changes.

- **New modules:** `agent_ops.cleanup_guard` and `agent_ops.clean_stale_guard`.
- **New test charter:** `tests.cleanup-guard`, the three new test files.
- **Edges into `cleanup_guard`:** from `cleanup`, `cleanup_gone`, `host_clean` and
  `clean_stale_guard`.
- **Edges out of `cleanup_guard`:** `cleanup_state`, `commands`, `dispatch_worktree` and
  `merge_holds`.
- **Edges out of `clean_stale_guard`:** `clean_evidence`, `cleanup`, `cleanup_guard`,
  `cleanup_state`, `commands`, `dispatch_worktree` and `merge_holds`.
- **Other new edge:** `cleanup_state` to `brief_records`.
- **Consumer and test lists:** updated to match those edges and tests.

All module names above are in the `agent_ops` namespace.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 2 | 2 | 0 | The shared locked read and the stale recheck import opposite sides of `agent_ops.cleanup`, so one module would form a cycle. |
| New external services or daemons | 0 | 0 | 0 | Runs inside the existing sweeps. |
| New protocols or wire formats | 0 | 0 | 0 | No stored data changes. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Plain functions over the existing locks and stores. |
| New lines | 670 in new charters | 670 | 0 | Caps of 105 and 145 runtime lines and 420 test lines. |

## Library search

not needed: the existing locks, ledgers, stores and Git runners supply every read.

## What stays open

- A file ignored by git is not archived and is removed with its worktree, as before.
- A change staged in the index and then reverted in the file is not archived.
- A process that outlives its closed pane keeps the worktree. This was tested with a fake
  Herdr only.
- A stale worktree kept after its pane closed is left to the ordinary cleanup rules.
- The worktree reaper still uses the live panes read before it took the lock.

## Proof

Run the three new test files with every existing clean, cleanup, host, batch, merge-hold
and dispatch worktree test. Then run lint, type checks and
`agent-practice-sprawl check --strict`.

## Rollback

Revert the implementation commit and reinstall. No stored data changes shape.
