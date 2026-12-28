---
kind: plan
status: draft
created: 2026-12-28
last_verified: 2026-12-28
---

# Retire done worker panes without reaping protected work

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** changing pane-only worker retirement, cleanup worktree reaping, or how
  cleanup reads verification batch membership.
- **Search terms:** pane-only retirement, pending batch member, reaped during CI, batch
  integration lease, pending_batch_dispatch_ids, clean_pane_retirement, open worker blocker.
- **Source:** handoff `h-20261228-1859-7ca2`; design `b-20261228-1859-0df3`; scope review
  `b-20261228-1959-bf8d`; race cause `b-20261228-2000-79c4`; failed gate
  `b-20261228-1855-5e4b`; behavioral reference commit
  `8bd7c94cf0b20a2dfcbd30fd61824c692d4933e4`.

## Goal

`agent-ops clean` will close the pane of a finished worker whose dispatch still has an open
blocker or decision, a merge hold, or a pending batch membership. It will not remove that
worker's worktree, branch or dispatch record, in the same sweep or any later one, until
those dispositions clear. Cleanup will also stop reaping a dispatch while it is a pending
member of a verification batch, which today breaks post-merge batch CI.

## Why this is needed

Three batch holds today had one cause (`b-20261228-2000-79c4`). After the batch merged a
member into `refs/heads/master`, `dispatch_worktree_batch._checking` released
`dispatch_lock` for CI. Within 20 seconds the clean sweep took that lock in
`cleanup_worktrees.py` (the `dispatch_lock(..., fail_fast=True)` call), saw the branch merged,
removed the worktree and branch, and called `finish_records(..., "reaped")` from
`cleanup.py`. The row changed from `active` to `reaped` and gained `ended_at`, so the batch's
full-row comparison raised "Batch worker records changed during full verification".
Timeline: `945b3f5`/`d-20261228-1645-b6d5`, `2ac85b2`/`d-20261228-1832-0104`,
`ad27b0a`/`d-20261228-1707-e30c`.

The guard gap is in `cleanup.run_cleanup`: `pending_integration_ids` counts only rows with
`status == "active"`. It never reads `Batch.pending()` and never checks the batch lease.

A second gap is the pane path. Replay `b-20261228-1828-c3ce` showed that passing a pane ID
in `closed_panes` alone removed a clean conflict worktree with an open worker blocker.

## What must not change

- The batch's full-row comparison in `_checking`, its native checks, lease and evidence stay
  as they are. The fix does not teach `_checking` to ignore `status` or `ended_at`.
- Review protection, worktree protection and every current active, run, dirty, locked and
  focused check stay in force on every path.
- The archive and supersession policy, including the verified supersession exception for
  open worker briefs, stays unchanged.
- No baseline entry, budget cap, threshold or exception is added or weakened. No timer,
  installer, archive or `d-20261227-1915-9cfc` file is touched.

## Architecture

### Read pending batch membership through the dispatch facade

Add exactly one public function to `agent_ops.dispatch_worktree`:

```python
def pending_batch_dispatch_ids(repo: Path, git: Runner) -> frozenset[str] | None: ...
```

It calls `verification_batch.tracked_batch(repo, "master", git)` and `Batch.pending()`, the
existing owners of the ledger and its meaning. It returns dispatch IDs only. The repo-wide
`has_pending_batch` and the hold-writing `pipeline_hold_refusal` are not reused.

The return value has a strict meaning:

- An empty set means the ledger was read completely and has no pending member. A missing
  ledger file counts as readable and empty.
- `None` means membership is unknown. Any caller treats `None` as "protect everything in
  this repo".

`ledger.read` today returns `[]` for a missing file, lets `PermissionError` and other
`OSError` escape, and silently skips lines it cannot parse (`b-20261228-1959-bf8d`, gap 2).
A skipped line can hide a `planned` member, so a corrupt ledger must not read as empty.
The facade therefore:

1. reads the raw ledger text from `batch.folder` before and after calling `entries()` and
   `pending()`, and returns `None` if the text changed between the two reads;
2. returns `None` when the count of nonblank lines in that stable text differs from the
   count of parsed entries, because a line was skipped;
3. maps `OSError`, `UnicodeError` and `ValueError` to `None`. `Batch.pending()` raises
   `ValueError` for a parsed event with a missing or invalid field
   (`verification_batch_store._field`);
4. returns `None` when `tracked_batch` returns `None` for a `master` target, because the
   common Git directory could not be read.

This uses only `Batch`'s public surface, so `ledger.py` is not changed. The ledger's own
`read` keeps its current behavior for its other callers. Only the new
facade adds the strict check.

### Protect pending members in the reaper

In `cleanup.run_cleanup`, add the facade's IDs for each repo to both
`pending_integration_ids` and `active_ids`. Compute it once per repo per pass, covering
dispatches whose worktree record is gone and orphan branch candidates.

Under the per-repo `dispatch_lock` in `cleanup_worktrees`, before any write, read
membership again through the facade:

- If the read returns `None`, skip every destructive action in that repo and report
  `"<repo>: batch ledger unreadable"`. This matches the existing `"store unreadable"`
  refusal.
- If membership grew since the pass started, protect the union for the rest of the pass.

Cleanup never touches the batch `integration.lock`. A probe, even a brief shared `flock`,
could make a concurrent `Batch.lease()` fail, because that lease uses `LOCK_EX | LOCK_NB`
and other callers take it without `dispatch_lock`. Exact membership re-read under
`dispatch_lock` is the protection. A dispatch enters `Batch.pending()` through its
`planned` event before the batch merges or releases `dispatch_lock`, so every member whose
row the batch compares is visible to that re-read.

### Protect pending members in every reaper that writes "reaped"

Three code paths call `finish_records(..., "reaped")`. All three get the same rule: under
`dispatch_lock`, read membership, skip pending IDs, and skip every ID in the repo when
membership is `None`.

- `cleanup.run_cleanup` with `cleanup_worktrees`, as above.
- `cleanup_gone.close_gone`, for records whose worktree is gone. It already re-decides under
  `dispatch_lock`; it must also re-read membership there before its `finish_records` call.
  `cleanup.py` passes the pass's pending IDs into `cleanup_gone.Sweep` as well.
- `clean_stale_reap._finish`, which force-removes a stale worker's worktree. It must take
  `dispatch_lock` for the repo, re-read membership, merge holds and open worker blockers or
  decisions, and refuse removal when any applies or membership is `None`.

Remove the direct `verification_batch` import from `cleanup_worktrees` that the reference
commit added. That import was gate failure 1. All batch reads go through the facade, which
`cleanup` may already import and which may already import `verification_batch`.

### Retire panes without feeding disk cleanup

Create the module `agent_ops.clean_pane_retirement` with three implementation files:

- `clean_pane_identity.py`: exact launch and agent binding, the final unfocused terminal
  recheck, and a read-only checkout binding.
- `clean_pane_evidence.py`: known empty-composer formats, strict process evidence, and proof
  that the linked checkout is clean and its branch tip matches.
- `clean_pane_retirement.py`: selecting waiting workers, the private outcome
  (`prepared`, `closed`, `close-failed`), and a bounded call to the existing pane-close
  operation. That operation is injected, so the module needs no import back into
  `clean_dirty` or `clean_sweep`.

Private outcomes hold no terminal text. The module rechecks just before close, refuses a
failed preparation, and keeps the prepared evidence if the final outcome cannot be written.

`clean` passes pane-only retired IDs into the same sweep's disk cleanup as protected IDs,
not as closed panes eligible for reaping. On later sweeps, protection is derived again from
the original briefs, merge holds and the pending batch ledger, so it lasts across sweeps
without new state. When those dispositions clear, ordinary cleanup applies again. The
ordinary sweep still reports dirty checkouts first. Panes with an outstanding disposition do
not enter stale archive cleanup. The disk handoff uses an existing sweep payload, so
`_clean_disk` keeps five parameters. The forced and legacy routes stay separate.

## Exact implementation write paths

The implementation dispatch may write these 14 paths and no others:

1. `agent-practice-sprawl.toml`
2. `plugin/scripts/agent_ops/dispatch_worktree.py`
3. `plugin/scripts/agent_ops/cleanup.py`
4. `plugin/scripts/agent_ops/cleanup_worktrees.py`
5. `plugin/scripts/agent_ops/clean.py`
6. `plugin/scripts/agent_ops/clean_dirty.py`
7. `plugin/scripts/agent_ops/clean_safety.py`
8. `plugin/scripts/agent_ops/clean_sweep.py`
9. `plugin/scripts/agent_ops/clean_pane_identity.py`
10. `plugin/scripts/agent_ops/clean_pane_evidence.py`
11. `plugin/scripts/agent_ops/clean_pane_retirement.py`
12. `plugin/scripts/agent_ops/cleanup_gone.py`
13. `plugin/scripts/agent_ops/clean_stale_reap.py`
14. `plugin/tests/test_clean_pane_retirement.py`

If any listed change needs another path or a new charter edge, the implementer stops and asks
the lead to amend this plan. Old test files stay unedited. Both regression cases from `8bd7c94` are ported
into the new suite.

## Charter changes

- Add the module `agent_ops.clean_pane_retirement` with the three files above, its own test
  file and `capabilities = ["subprocess"]`. Its cap is 260 runtime nonblank lines. The test
  file gets its own `tests.clean-pane-retirement` charter capped at 300 nonblank lines: the
  reference added 165 test lines for fewer cases, and this plan adds the batch, gone-record,
  stale-reap and malformed-ledger cases. No existing cap is raised.
- `agent_ops.clean` gains `agent_ops.clean_pane_retirement` in `may_import`. The new module
  lists `agent_ops.clean` as consumer. Its public surface is limited to the two entry files
  `clean` uses.
- The new module may import the public interfaces of `agent_ops.clean_evidence`,
  `agent_ops.clean_idle`, `agent_ops.dispatch_worktree`, `agent_ops.commands`,
  `agent_ops.divisions`, `agent_ops.stop_defer` and `agent_ops.tools`, as used. Add it to
  each of those modules' `consumers` list. The public surface of `agent_ops.tools` is only
  `jsontypes.py`.
- Add `plugin/tests/test_clean_pane_retirement.py` to the `tests` lists of
  `agent_ops.cleanup`, `agent_ops.cleanup_gone` and `agent_ops.dispatch_worktree`, and of the
  module that owns `clean_stale_reap.py`, so per-module selection runs it for each.
- `cleanup_gone` and `clean_stale_reap` already import `dispatch_worktree`; no edge is added.
- `cleanup` already imports `dispatch_worktree` and is a declared consumer. No edge is added
  from `cleanup` to `verification_batch`.

## Size limits

Counts are nonblank lines measured on base `ad27b0a1ac0b9d026c4c6c8949543e1226c7fa47`. They match
the earlier measurement on `b5fa528`: no file of these modules differs between the two.

| Module | Base | Reference `8bd7c94` | Cap | Target |
| --- | --- | --- | --- | --- |
| `agent_ops.clean` | 1269 | 1490 | 1271 | ≤ 1271 |
| `agent_ops.cleanup` | 1654 | 1679 | 1800 | ≤ 1700 |
| `agent_ops.dispatch_worktree` | 351 | 351 | 980 | ≤ 370 |
| `agent_ops.clean_evidence` | 563 | 563 | 517 | no growth |
| `tests.clean` | 2014 | 2139 | 1727 | no growth |
| `tests.cleanup-races` | 337 | 377 | 365 | no growth |

`clean` has two lines of headroom, so pane-specific decisions move to the new module.
Module weight targets: `clean` ≤ 350 (the reference was 397), `cleanup` ≤ 367, its current
baseline.

The reference commit failed 13 Sprawl checks (log `/var/tmp/ao-9460-verify-final.log`):
the boundary, CCN of `_idle_screen` 16, `pane_only_evidence` 17 and `_evaluate_worker` 18,
`_evaluate_worker` cognitive, `test_clean.py` module cognitive, booleans in `_exact_launch`
and `_same_done_worker`, file CCN sums 52/58/105/59 for `clean.py`, `clean_dirty.py`,
`clean_safety.py`, `clean_sweep.py`, and six parameters on `_clean_disk`. Limits are CCN and
cognitive ≤ 15 per function, file CCN sum ≤ 50, and 5 for parameters and complex booleans.
Base sums were 50/49/33/50. The split above returns each file to ≤ 50. Tests use typed
fixtures and small assertions instead of a conditional matrix.

## Unit pane-retirement

One atomic unit, dispatched with `--design` and `--plan` naming this file and
`--unit pane-retirement`.

**Contract:** run the new suite `plugin/tests/test_clean_pane_retirement.py` and the existing
clean and cleanup tests, then exact-tip `just ci` on disk-backed scratch through
`agent-ops verify --run`.

**Required regressions,** each with real Git and the close-runner seam:

1. **Applied concurrent cleanup.** In a temporary state dir and repo, track one batch with
   one pending member. Drive `dispatch_worktree_batch` integration so the real `_checking`
   partial is installed, the member is merged into `master` and `dispatch_lock` is released
   for CI. From the CI hook, run `cleanup.run_cleanup` in apply mode and the clean stale
   reap path. Assert 0 reaped, the worktree and branch present, and the dispatch row
   unchanged. `_checking` must not raise. Repeat with the worktree already removed, so
   `cleanup_gone.close_gone` sees the record, and assert the row is not marked `reaped`.
2. **Unreadable or malformed ledger.** With an unreadable ledger file, with one corrupt
   line before a `planned` entry, and with a `planned` entry missing its `dispatch` field,
   `pending_batch_dispatch_ids` returns `None` and the repo's
   destructive actions are refused. A missing ledger file returns an empty set.
3. **Open blocker kept through close.** A clean conflict worktree with an open worker
   blocker keeps its worktree, branch, record and blocker during and after an actual close
   request, on that sweep and the next.
4. **Pane refusals.** Focus and identity changes, drafts, child or background processes,
   dirty checkout, missing evidence, active batch and failed preparation each hold the pane.
5. **Outcome write failure** keeps the prepared evidence.
6. **Preview** mutates nothing.

There is no separate runtime prerequisite and no dependency on the cleanup timer rollout.

## Tech Stack

Python in the existing `agent_ops` plugin package, Git subprocesses through the existing
`Runner`, `fcntl` file locks, and pytest. No new services, protocols or dependencies.

## Global Constraints

The verification batch ledger and `verification_batch_store.Batch` own batch membership.
`dispatch_worktree_store.dispatch_lock` and the batch `integration.lock` stay the only locks.
Cleanup reads membership only through the `agent_ops.dispatch_worktree` facade. Every unknown
result fails closed for that repo. Writes stay limited to the 14 paths above, and the module
boundaries in [`agent-practice-sprawl.toml`](../../agent-practice-sprawl.toml) change only as
listed under "Charter changes".

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | `agent_ops.clean_pane_retirement`, recommended by design `b-20261228-1859-0df3` and review `b-20261228-1959-bf8d` under `b-20261215-0019-6c56`, moves pane decisions out of `clean`, which has two lines of headroom. |
| New external services or daemons | 0 | 0 | 0 | Runs inside the existing clean sweep. |
| New protocols or wire formats | 0 | 0 | 0 | Reuses the batch ledger and dispatch records. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One facade function over existing batch reads. |
| New lines | 560 in new charters | ≤ 560 | 0 | At most 260 runtime and 300 tests in new charters; existing modules stay within the targets above. |

## Library search

not needed: the standard library `fcntl` and the existing batch ledger, dispatch store and
pane-close operation supply every lock, read and close this plan uses.

## Not in scope

Recovery of the three held batches is a separate lead decision. Each member's work is
already on `master`.
