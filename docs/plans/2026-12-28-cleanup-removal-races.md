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
2. The merge-hold lock. Host cleanup holds it across its checks and removal. The stale
   reaper does its slow reads first and holds it only to reread the record, holds, briefs,
   fence and batch and to remove. The record close in `cleanup_gone` already held it.
3. The store file lock, taken inside `finish_records`.

The worktree reaper keeps its existing hold rechecks and does not take the merge-hold lock.
Brief filing takes none of these locks, so a brief filed between the last read and the
removal is not seen.

## Changes

| Path | Change |
| --- | --- |
| Worktree reaper and branch pruning | Pending batch members count as in use. An unreadable ledger skips the repository. Reaped records are written under its lock after a fresh read. |
| Records with no worktree | A pending batch member stays open, as does every record of a repository with an unreadable ledger. |
| Stale reaper | Skips batch members. Removes only if the record, holds, briefs, fence, batch, live agents, process directories, branch, commit, files and status still match. The check runs again after the merge-hold lock is taken. A failed removal leaves the record open. |
| Host cleanup | Each removal and each prune reads the dispatch ledger, batch ledger, briefs and holds under the repository's lock. |
| `briefs_readable` | An entry that does not decode makes the briefs unreadable. The clean sweep alerts `oversee` once for each damage to a file. |
| Kept stale worktrees | The reaper stores an entry in `clean-stale-kept.json` before it closes a pane, then waits up to 5 seconds, with no lock held, for processes to leave. A tree is retried only if a lingering process or a busy dispatch lock was the sole blocker, the record is still `active` with the same worktree and branch, and the saved state is unchanged. Every other kept tree is reported once and left to the lead. A changed tree is archived once and the notice names the new ref. |
| Kept-tree notices | A division with no desk sends to `oversee`. A notice that does not send stays in the store, including the archive ref of a removed tree. An unreadable store is left untouched, `oversee` is alerted once and stale panes with a recorded dispatch worktree stay open and no kept tree is retried. |
| Overlapping sweeps | One non-blocking lock covers the retries and the pane loop. A sweep that cannot get it skips that part and says so. |
| Refused close and failed retry | A refused close restores the earlier entry. A close that timed out keeps the new one. An unsent notice is carried into the next. A retry that raises is logged, alerted once to `oversee` and does not stop the rest. |
| Nested repositories | The stale reaper, worktree reaper and host cleanup keep a tree with a `.git` below its top folder, including submodules. |
| Run batch members | A member protects its recorded and conventional run worktree and branch. |

A primary checkout with no `agent-ops` folder in its git directory has never had a batch
ledger, so no git call is made for it.

An open hold or brief keeps a stale worktree unless the auto-reap rule, read again under
the lock, still proves a successor or a landed branch.

The last recheck and `git worktree remove` are separate steps, so a write landing between
them is still lost.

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
- `plugin/scripts/agent_ops/clean_stale_save.py` (new)
- `plugin/scripts/agent_ops/clean_stale_kept.py` (new)
- `plugin/scripts/agent_ops/clean_stale_store.py` (new)
- `plugin/scripts/agent_ops/cleanup_nested.py` (new)
- `plugin/scripts/agent_ops/cleanup_branches.py`
- `plugin/scripts/agent_ops/cleanup_worktree_eval.py`
- `plugin/scripts/agent_ops/host_clean_git.py`
- `plugin/tests/test_clean_stale_kept.py` (new)
- `plugin/tests/test_cleanup_locks.py` (new)
- `plugin/tests/test_clean_stale_reap.py`: the fixtures become shared, and the fake Herdr
  answers `pane list` and `agent list`. No assertion changes.
- `agent-practice-sprawl.toml`
- `docs/plans/2026-12-28-pane-only-worker-retirement.md`: its check also runs the three
  new test files.

## Charter changes

No existing cap, exception, baseline or threshold changes.

- **New modules:** `agent_ops.cleanup_guard`, `agent_ops.clean_stale_guard`
  (`clean_stale_guard.py` and `clean_stale_save.py`), `agent_ops.clean_stale_kept` and
  `agent_ops.clean_stale_store`.
- **Added to `agent_ops.cleanup`:** `cleanup_nested.py`.
- **New test charters:** `tests.cleanup-guard` and `tests.cleanup-kept`.
- **Edges into `cleanup_guard`:** from `cleanup`, `cleanup_gone`, `host_clean` and
  `clean_stale_guard`.
- **Edges out of `cleanup_guard`:** `cleanup_state`, `commands`, `dispatch_worktree` and
  `merge_holds`.
- **Edges out of `clean_stale_guard`:** `clean_evidence`, `cleanup`, `cleanup_guard`,
  `cleanup_state`, `commands`, `dispatch_worktree` and `merge_holds`.
- **Edges out of `clean_stale_kept`:** `clean_stale_guard`, `clean_stale_save`,
  `clean_stale_store`, `cleanup_state` and `dispatch_worktree`.
- **Edges out of `clean_stale_store`:** `clean_archive`, `commands`, `dispatch_worktree`,
  `divisions` and `tools`.
- **Declared imports:** each new module and test charter has a `may_import` list.
- **Other new edge:** `cleanup_state` to `brief_records`.
- **Consumer and test lists:** updated to match those edges and tests.

All module names above are in the `agent_ops` namespace.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 4 | 4 | 0 | The shared locked read and the stale recheck import opposite sides of `agent_ops.cleanup`. Retrying kept trees is a separate job from checking them. The store is a fourth module because the retry module would exceed its 175 lines. |
| New external services or daemons | 0 | 0 | 0 | Runs inside the existing sweeps. |
| New protocols or wire formats | 0 | 0 | 0 | No stored data changes. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Plain functions over the existing locks and stores. |
| New lines | new charters only | measured plus 15% | 0 | No existing cap is raised. |

## Library search

not needed: the existing locks, ledgers, stores and Git runners supply every read.

## What stays open

- **Ignored files are removed with a worktree.** Every removing path deletes files that
  git ignores, and no archive holds them. Only nested repositories are kept.
- A change staged in the index and then reverted in the file is not archived.
- A stale worktree kept for a nested repository stays until someone moves that folder.
- The merge-time, `dispatch-cleanup` and offload removals also keep a tree with a nested
  repository. A finished merge still counts as landed. The two merge-time removals file one
  `info` brief. Offload cleanup prints the kept workspace to stderr on each run. Retirement
  already refused ignored files.

### Follow-ups

- A brief filed after the last read and before the removal is missed, because filing takes
  no lock.
- Resolved for worktree removal: the reaper reads Herdr and the briefs again just before
  each removal. An unreadable answer keeps the tree. Branch pruning and record closing
  still use the pass's first read.

## Proof

Run the new test files with every existing clean, cleanup, host, batch, merge-hold
and dispatch worktree test. Then run lint, type checks and
`agent-practice-sprawl check --strict`.

## Rollback

Revert the implementation commit and reinstall. No stored data changes shape.
