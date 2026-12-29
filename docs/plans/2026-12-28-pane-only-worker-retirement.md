---
kind: plan
status: draft
created: 2026-12-28
last_verified: 2026-12-28
---

# Close a finished worker's pane without touching its work

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** changing pane-only worker retirement, or how cleanup protects a dispatch
  that has an open worker blocker or decision.
- **Search terms:** pane-only retirement, clean_pane_retirement, open worker blocker, live
  conflict worker, active_dispatch_ids, stale reap, pending_batch_dispatch_ids.
- **Source:** handoff `h-20261228-1859-7ca2`; failed candidate `b-20261228-2342-b3a4`; scope
  ruling `b-20261228-2305-d57e`; lock review `b-20261228-2309-f339`; design
  `b-20261228-1859-0df3`; race cause `b-20261228-2000-79c4`.

## Goal

`agent-ops clean` will close the pane of a finished worker that is held only because its own
blocker or decision brief is open. The close removes nothing else. The worktree, branch,
dispatch record and brief stay until someone resolves the brief.

This new step leaves the pane open when anything is in doubt. That includes a merge hold, a
retirement fence, a pending verification batch, an unclear identity and any sign of work. The
lead set this limit in `b-20261228-2305-d57e`.

One existing rule still applies to the panes this step leaves open. `clean` already closes
any pane that has waited 24 hours on its lead, and tells the lead. It does not check merge
holds or batches first. This plan keeps that rule, as the charter review advised in
`b-20261228-2258-e587`. The work behind such a pane is now protected by the same open brief.

## Why the last candidate is replaced

Candidate `827b744970d519c748ee3b10d7afab61865e72aa` tied pane closure to a rewrite of three
cleanup paths that delete work. Its tests passed, but four Sprawl checks failed and review
found two ways to lose work (`b-20261228-2342-b3a4`).

This plan separates the two. Pane closure becomes a step that deletes nothing, and the
deleting paths change only where they fail to respect an open brief. The four review
findings are answered this way:

| Finding on `827b744` | Answer here |
| --- | --- |
| A live worker whose record says `conflict` can lose its worktree. | Cleanup now counts `conflict` records as live, the same as `active` ones. |
| The stale reaper saves work first and force-removes later, so edits made in between are lost. | The stale reaper now skips any dispatch with an open brief. The gap remains for dispatches without one; see [What this plan leaves alone](#what-this-plan-leaves-alone). |
| The removal check ignores the retirement fence. | Pane closure refuses a fenced dispatch. No new removal check is added. |
| Removal skips the merge-hold lock. | Pane closure takes no lock and removes nothing. |

Start from the current base on `master`, `f67c9f91650e20bf490521a101de12c73020d540`. Do not
merge the last candidate or the earlier attempts `ee560a4`, `d316107` and `6a7b83a`. Three
pieces of `827b744` are reused unchanged, as listed under
[Exact write paths](#exact-write-paths).

## How the close works

The step runs once per local sweep, after the normal hold decision and before the stale
reaper. It looks only at panes the sweep already held with the reason
`waiting on lead: open brief <id>`. It is skipped for remote machines, `--force`,
`--shutdown-all` and sweeps that exclude finished workers.

For each such pane, `clean_pane_retirement.retire` does the following:

1. Read the brief again. The dispatch must still have an open blocker or decision.
2. Match the launch record, pane, agent name, repository and dispatch record exactly. The
   record must be `active` or `conflict`. A read-only dispatch has no record, so it must sit
   in the launch repository's primary checkout.
3. Refuse an open merge hold on the dispatch or its branch, a retirement fence, and a
   pending batch member. An unreadable hold store or batch ledger also refuses.
4. Check the checkout. A recorded worktree must be clean and on its expected branch. A
   read-only worker only needs its launch repository's primary checkout to be readable. That
   checkout may be dirty, because the worker had no permission to write there. Then require no
   child process and a known empty prompt with no background work.
5. Ask Herdr for the agent again. It must be finished, unfocused and unchanged.
6. Append a `pane-only-close` event with the dispatch, pane, brief and branch tip. If the
   event cannot be written, stop.
7. Repeat step 5, then run `herdr pane close`.

A refusal keeps the original hold reason. This matters because the stale reaper acts on
reasons such as `uncommitted worktree changes`, and a new reason could trigger it.

A preview runs steps 1 to 5, prints the line and writes nothing.

A closed pane goes into a new `SweepAcc.pane_only` map, not into `SweepAcc.closed`. The
sweep reports both, but passes only `closed` to disk cleanup.

## Why every sweep keeps the work

A pane closes only while its dispatch has an open brief, and that same brief is what each
deleting sweep checks. These are all the scheduled or sweeping paths that can remove a
worktree, branch or record:

| Path | What protects a briefed dispatch | Change |
| --- | --- | --- |
| Worktree reaper, `cleanup_worktrees` | Its ID is in `active_ids`. | `active_dispatch_ids` returns every dispatch with an open brief, whatever its record status. |
| Leftover branch pruning, `cleanup_branches` | The same `active_ids`. | Same change. |
| Closing records with no worktree, `cleanup_gone` | The same function, read again under the locks. | Same change. |
| Stale reaper, `clean_stale_reap` | It never plans a removal for a briefed dispatch, unless a successor is proven. | New check on a fresh read of the briefs, so a brief filed mid-sweep counts. |
| Host cleanup, `host_clean` | It handles offload workspaces and warm clones, not `.worktrees` in a repository. It also keeps `active` and `conflict` dispatches. | None. |
| Integration | An open blocker or decision holds the merge. | None. |

The verified supersession exception stays. A dispatch with a proven successor can still be
cleaned up while its brief is open. The pane step never sees one, because the sweep does not
hold it.

`dispatch-cleanup` and `dispatch-retire` are commands a lead runs on one named dispatch.
They keep their own checks and are not part of any sweep.

### A cleanup pass that is already running

Two sweeps can overlap, so the order of reads matters. A cleanup pass reads live panes first
and open briefs second. There are two cases:

- The pane was still open at the first read. The pass treats the worker as live and keeps
  its work.
- The pane was already gone. The brief was open before the pane closed, so the second read
  finds it.

The new `active_dispatch_ids` docstring states this order, and a test fixes it. Within one
`clean` run the pane list predates the close, so disk cleanup still sees the pane as live.

### Lock order

Pane closure takes none of the locks that guard dispatch work, so it cannot break their
order or wait on them. The event log takes its own short file lock. Cleanup keeps its
current order: the repository's dispatch lock, then the merge-hold lock, then the store's
file lock. A close still succeeds while another process holds the dispatch lock. Disk cleanup
then skips that repository with `dispatch lock busy`.

### Late edits

Nothing is deleted at close, so an edit made after the clean check stays in the worktree.
Later sweeps keep it while the brief is open. After that, ordinary cleanup treats it as
uncommitted work.

### Unreadable briefs

Today a damaged brief file reads as "no briefs", which removes the protection. With this
change, when any file in `briefs/` is not a JSON list, the cleanup pass stops and reports
`store unreadable`, its existing refusal. The stale reaper then plans no worktree removal. It
still closes panes held only for leftover processes, because that removes no work.

## What changes for leads

- A dispatch with an open blocker or decision keeps its worktree, leftover branch and record
  until the brief is resolved, whatever its record status. Today that holds only for `active`
  records.
- Cleanup now reports those worktrees as `active` before it inspects them. Leads get no
  separate dirty or unmerged report for them, and an open dirty report about one can resolve
  itself. The worker's own brief is then the only reminder.
- A dirty pane whose agent has exited is no longer archived and removed after five minutes
  if its brief is open. It stays until the brief is resolved.
- One damaged brief file stops worktree cleanup, and stale worktree removal, on that machine
  until it is repaired.
- After a pane closes, later sweeps can remove its temporary folder under `/tmp/agent-ops`,
  as they do for any closed pane.

One small gap remains. A prompt that arrives between the last check and the close is lost
with the pane, though the files are safe. Herdr's guarded close would remove that gap, but
the installed Herdr does not offer it yet. See
[the guarded close plan](2026-12-28-guarded-owner-chat-close.md).

## Exact write paths

The implementation may write these 13 paths and no others:

| Path | Change |
| --- | --- |
| `agent-practice-sprawl.toml` | The charter entries below. |
| `plugin/scripts/agent_ops/clean_pane_identity.py` | New. Take it unchanged from `827b744`. |
| `plugin/scripts/agent_ops/clean_pane_evidence.py` | New. Take it unchanged from `827b744`. |
| `plugin/scripts/agent_ops/clean_pane_retirement.py` | New. Write it for this plan; the `827b744` version is not reused. |
| `plugin/scripts/agent_ops/dispatch_worktree.py` | Add `pending_batch_dispatch_ids`, unchanged from `827b744`. It returns the pending members, or `None` when the ledger cannot be trusted. |
| `plugin/scripts/agent_ops/clean_safety.py` | Import `read_only_repo` from `clean_pane_identity` and drop the local copy. |
| `plugin/scripts/agent_ops/clean_sweep.py` | Add the `pane_only` field and merge it. |
| `plugin/scripts/agent_ops/clean.py` | Call the step before the stale reaper and report `pane_only`. |
| `plugin/scripts/agent_ops/clean_stale_reap.py` | In `_plan`, read the briefs again and pass that fresh set to `is_auto_reapable`. Skip a briefed dispatch unless it returns true, which then needs a proven successor. Plan no removal when briefs are unreadable. |
| `plugin/scripts/agent_ops/cleanup_events.py` | Add `briefs_readable`. |
| `plugin/scripts/agent_ops/cleanup_live.py` | Return every dispatch with an open brief, and count `conflict` as live. |
| `plugin/scripts/agent_ops/cleanup.py` | Refuse the pass when briefs are unreadable. |
| `plugin/tests/test_clean_pane_retirement.py` | New. The regressions below. |

`cleanup_worktrees.py`, `cleanup_gone.py`, `clean_dirty.py` and every existing test file stay
unedited. If the work needs another path or charter edge, stop and ask the lead to amend this
plan.

## Charter changes

No existing cap, exception, baseline or threshold changes. The lead and an independent expert
grant these exact entries, not the bare Sprawl digest:

- **New module `agent_ops.clean_pane_retirement`:** the three `clean_pane_*` files, a cap of
  270 lines and the `subprocess` capability. Its public files are `clean_pane_identity.py`
  and `clean_pane_retirement.py`. Its only consumer is `agent_ops.clean`.
- **New test charter `tests.clean-pane-retirement`:** the new test file, with a cap of 430
  lines.
- **Edge in:** `agent_ops.clean` to `agent_ops.clean_pane_retirement`.
- **Edges out:** `agent_ops.clean_pane_retirement` to `agent_ops.base`,
  `agent_ops.clean_evidence`, `agent_ops.clean_idle`, `agent_ops.commands`,
  `agent_ops.dispatch_worktree`, `agent_ops.merge_holds`, `agent_ops.stop_defer` and
  `agent_ops.tools`. Each of those modules lists the new one as a consumer.
- **Test lists:** add the new test file to `agent_ops.clean`, `agent_ops.cleanup`,
  `agent_ops.cleanup_state` and `agent_ops.dispatch_worktree`.

Compared with the grants in `b-20261228-2259-b7a7`, the edge to `agent_ops.divisions` is gone
and the edges to `agent_ops.base` and `agent_ops.merge_holds` are new. `clean_stale_reap.py`
still belongs to no module. Giving it one is separate work.

## Measured prototype

A scratch prototype of all 13 paths on `f67c9f9` was built to check this plan. It is not
reviewed code. Counts are nonblank lines:

| Module | Before | Prototype | Cap |
| --- | --- | --- | --- |
| `agent_ops.clean` | 1269 | 1249 | 1271 |
| `agent_ops.cleanup` | 1654 | 1658 | 1800 |
| `agent_ops.cleanup_state` | 365 | 378 | 410 |
| `agent_ops.dispatch_worktree` | 351 | 367 | 980 |
| `agent_ops.clean_pane_retirement` | none | 240 | 270 |

- Before the commit, Sprawl reported 17 failures. All were the charter edges and consumer
  entries listed above. Once committed, it reported 0, with no function or file complexity
  finding.
- All 48 cases in the new test file passed. The file has 419 nonblank lines.
- Nineteen copies each undid one protection, and every copy failed at least one case.
- All 228 existing clean and cleanup tests passed on this prototype.
- The full test suite ran only on an earlier prototype, before the final stale-reaper change.
  It finished with 4,734 passed, 2 skipped and none failed. The implementation still needs
  its own full `just ci`.

## Unit pane-retirement

Build this as one unit. Dispatch it with `--design` and `--plan` naming this file and
`--unit pane-retirement`. Run the new test file and the existing clean and cleanup tests
first. Then run `agent-ops verify --run` on the exact commit, which selects full `just ci`.

### The shared fixture

Every test starts from one finished worker, built with real Git and a fake Herdr:

- **State:** keep state in the test folder's `agent-ops` subfolder. Tests that run a sweep also
  set `XDG_STATE_HOME` to the test folder. The retirement fence and the event log read the
  default state folder, not the `state_dir` argument.
- **Work:** dispatch `d-conflict` has a clean worktree at
  `repo/.worktrees/dispatch-d-conflict` on branch `dispatch/d-conflict`, at the `master` tip.
  Its record says `conflict`, with agent `ao-d-conflict` and creation time 10.
- **Brief:** one open worker `blocker` whose run ID is `d-conflict`.
- **Launch:** `dispatches/d-conflict.json` holds `dispatch_id`, `pane` `wAO:p1`, `agent`,
  `machine` `local` and `repo`.
- **Herdr:** the pane is `done`, unfocused and inside the worktree. The agent row adds
  `agent` `codex`, `terminal_id` `t1`, `state_change_seq` 5 and `interactive_ready` true.
  `agent get` returns that row. `process-info` returns an empty `foreground_processes` list.
  A successful close empties both lists.
- **Screen:** a line of 40 `─`, a line with only `›`, and another line of 40 `─`.
- **Clock:** sweeps run at 100,000 seconds and 60 seconds later. Direct cleanup and stale-reaper
  tests run at 10,000,000,000 seconds, so no grace period applies.

Three groups of tests change that setup:

- **Read-only worker:** remove the worktree and empty the dispatch store. Give the launch
  record `mode` `review` or `build` and an empty `write_paths` list. The pane sits in the
  primary checkout.
- **Stale reaper:** call `reap_stale` directly on a second pane, `w:2`, in the same worktree.
  It is already held, with a reason such as `unmerged commits`, and has no agent. Run it
  twice, `STALE_AGENT_SECONDS` apart, with the real `auto_reap_checker`. For the late brief,
  pass an empty `waiting` map while the brief file exists.
- **Proven successor:** add a `merged` record for `d-new`, created at 15, with its own branch,
  agent and worktree path. Add the supersession hold with the `sup_hold` helper at time 20.

"Kept" means the worktree exists, the branch tip and full record are unchanged, the brief is
open, and no `refs/archive/` ref was made.

### Cases that must leave the pane open

`test_doubt_leaves_the_pane_open` runs a whole sweep per case. Each expects no close command,
the original hold reason and kept work.

| Case | Change to the fixture |
| --- | --- |
| Focused, replaced or resumed | `agent get` returns `focused` true, `terminal_id` `t2`, or status `working`. |
| Draft | The prompt line has text after `›`. |
| No process evidence | `process-info` returns nothing. |
| Dirty | An untracked file sits in the worktree. |
| Wrong branch | The worktree is on branch `other`. |
| No launch record | The launch file is deleted. |
| Launch mismatch | The launch file names another repository, or another agent. |
| Record already merged | The record status is `merged`. |
| Merge hold | An open hold names the dispatch, or names its branch. |
| Fence | `retirement-d-conflict.json` exists. |
| Pending batch | The `master` ledger has a `planned` event for the dispatch. |
| Unreadable ledger | The ledger's only line is `{not json`. |

`test_step_repeats_checks_the_sweep_made_earlier` calls the step alone, after the sweep has
loaded its state. A child process, background work, an unreadable hold store or a brief
resolved in that moment each prevents the close.

### The other tests

All are in `test_clean_pane_retirement.py`.

| Test | What it proves |
| --- | --- |
| `test_close_keeps_work_on_this_sweep_and_the_next` | A real close request is sent, one event is written, and the work is kept over two sweeps. |
| `test_late_edit_after_the_close_stays_in_the_worktree` | A file written during the close survives three sweeps. |
| `test_unmerged_commit_is_kept_with_an_open_brief` | An unmerged commit stays on its branch. |
| `test_disk_cleanup_never_sees_the_pane_as_closed` | Disk cleanup gets no pane-only ID and still sees the pane in the snapshot. |
| `test_preview_closes_and_writes_nothing` | A preview sends no close and changes no state file. Existing code may still create empty `.lock` files. |
| `test_failed_close_keeps_the_pane_held` | A failed close is reported and the pane stays held. |
| `test_worker_that_changes_after_the_event_stays_open` | The last check runs after the event is written. |
| `test_step_runs_only_in_an_ordinary_local_sweep` | The step does nothing for a remote machine, `--force`, or a sweep that excludes finished workers. |
| `test_shutdown_all_uses_its_own_route` | `--shutdown-all` never calls the step. |
| `test_worker_without_a_record_must_be_read_only` | A `review` worker in the primary checkout closes. The same worker launched as `build` does not. |
| `test_close_takes_no_lock_and_works_while_the_repo_lock_is_held` | The close works while the dispatch lock is held, and disk cleanup reports it busy. |
| `test_open_brief_protects_every_status_after_the_pane_is_gone` | `active`, `conflict` and `merged` records keep their work. |
| `test_open_brief_protects_record_and_branch_without_a_worktree` | A missing worktree does not close the record or prune the branch. |
| `test_live_conflict_worker_without_a_brief_is_kept` | A live agent protects a `conflict` record even when its pane sits elsewhere. |
| `test_cleanup_reads_live_panes_before_briefs` | The read order that protects overlapping sweeps. |
| `test_unreadable_briefs_stop_worktree_cleanup` | A damaged brief file refuses the pass. |
| `test_stale_reap_of_a_second_pane_keeps_late_edits` | A second pane in the worktree, with an exited agent and a dirty file, triggers no archive or removal. |
| `test_stale_reap_sees_a_brief_filed_after_the_sweep_began` | A brief missing from the sweep's loaded state still protects a clean, landed worktree. |
| `test_stale_reap_removes_nothing_when_briefs_are_unreadable` | No worktree is removed, and a pane held only for leftover processes still closes. |
| `test_stale_reap_still_clears_a_verified_superseded_worker` | A proven successor still allows removal while the brief is open. |
| `test_batch_membership_is_exact_or_unknown` | The ledger reader returns exact members, or `None` for a bad entry. |
| `test_resolving_the_brief_returns_the_worktree_to_cleanup` | Protection ends when the brief is resolved. |

### Rollout and rollback

After isolated proof, the rollout in `h-20261228-1859-7ca2` still checks the lead's machine for a
closed pane, a kept worktree and brief, and an untouched active worker. To undo the change,
revert the one implementation commit and reinstall. No stored data changes shape.

## Units

The table names only modules that exist today. The new module is listed under
[Charter changes](#charter-changes). The check runs the new test file and every test that
imports a changed module.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| pane-retirement | Pane-only close that every sweep respects | agent_ops.clean, agent_ops.cleanup, agent_ops.cleanup_state, agent_ops.dispatch_worktree, tests.cleanup-worktrees, tests.dispatch_worktree | | no | `just test plugin/tests/test_clean_pane_retirement.py plugin/tests/test_clean_hold.py plugin/tests/test_clean.py plugin/tests/test_clean_receipt.py plugin/tests/test_clean_stale_reap.py plugin/tests/test_cleanup_gone.py plugin/tests/test_cleanup.py plugin/tests/test_cleanup_races.py plugin/tests/test_cleanup_state.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_desks.py plugin/tests/test_dispatch_release.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_folder_trust.py plugin/tests/test_host_clean.py plugin/tests/test_install_rehearsal.py plugin/tests/test_integrate.py plugin/tests/test_interactive.py plugin/tests/test_merge_hold_retirement.py plugin/tests/test_merge_holds.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_native_reports.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pane_tmp.py plugin/tests/test_parallel_integration.py plugin/tests/test_pipeline.py plugin/tests/test_plugin_scope.py plugin/tests/test_preempt.py plugin/tests/test_relabel.py plugin/tests/test_run_unit_gates.py plugin/tests/test_stop_defer.py plugin/tests/test_token_usage.py plugin/tests/test_verification_batch.py plugin/tests/test_verification_batch_recovery.py plugin/tests/test_verification_gates.py plugin/tests/test_verification_push.py plugin/tests/test_wake.py plugin/tests/test_worktree_gate.py plugin/tests/test_cleanup_guard.py plugin/tests/test_clean_stale_guard.py plugin/tests/test_clean_pane_refusals.py plugin/tests/test_clean_stale_kept.py plugin/tests/test_cleanup_locks.py` |

## Acceptance contract

```toml
[[unit]]
id = "pane-retirement"
title = "Pane-only close that every sweep respects"

[[unit.check]]
kind = "path"
path = "plugin/scripts/agent_ops/clean_pane_retirement.py"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_close_keeps_work_on_this_sweep_and_the_next"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_late_edit_after_the_close_stays_in_the_worktree"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_preview_closes_and_writes_nothing"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_disk_cleanup_never_sees_the_pane_as_closed"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_failed_close_keeps_the_pane_held"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_doubt_leaves_the_pane_open"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_step_repeats_checks_the_sweep_made_earlier"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_step_runs_only_in_an_ordinary_local_sweep"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_worker_without_a_record_must_be_read_only"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_shutdown_all_uses_its_own_route"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_worker_that_changes_after_the_event_stays_open"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_close_takes_no_lock_and_works_while_the_repo_lock_is_held"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_open_brief_protects_every_status_after_the_pane_is_gone"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_open_brief_protects_record_and_branch_without_a_worktree"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_resolving_the_brief_returns_the_worktree_to_cleanup"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_live_conflict_worker_without_a_brief_is_kept"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_unreadable_briefs_stop_worktree_cleanup"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_cleanup_reads_live_panes_before_briefs"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_stale_reap_of_a_second_pane_keeps_late_edits"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_stale_reap_sees_a_brief_filed_after_the_sweep_began"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_stale_reap_removes_nothing_when_briefs_are_unreadable"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_stale_reap_still_clears_a_verified_superseded_worker"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_batch_membership_is_exact_or_unknown"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_clean_pane_retirement.py::test_unmerged_commit_is_kept_with_an_open_brief"
```

## Tech Stack

Python in the existing `agent_ops` plugin package, the existing Git and Herdr runners, and
pytest. No new service, protocol or dependency.

## Global Constraints

- Pane closure never removes a worktree, branch, record or brief, and never passes its pane
  to disk cleanup as closed.
- Any unknown answer keeps the pane open.
- Writes stay within the 13 paths above. Module boundaries in
  [`agent-practice-sprawl.toml`](../../agent-practice-sprawl.toml) change only as listed under
  "Charter changes".

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | `agent_ops.clean_pane_retirement` keeps pane decisions out of `agent_ops.clean`, which has two lines of headroom. |
| New external services or daemons | 0 | 0 | 0 | Runs inside the existing clean sweep. |
| New protocols or wire formats | 0 | 0 | 0 | One new event kind in the existing event log. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One ledger reader on the existing dispatch interface. |
| New lines | 700 in new charters | ≤ 700 | 0 | At most 270 runtime and 430 test lines. |

## Library search

not needed: the existing brief store, dispatch store, batch ledger, event log and Herdr
runner supply every read and close this plan uses.

## What this plan leaves alone

These problems exist on `f67c9f9` today. Pane closure neither needs them fixed nor makes them
worse. [The cleanup removal races plan](2026-12-28-cleanup-removal-races.md) takes up the
first three. The first two still need their own design dispatch:

- **Cleanup can remove a batch member during post-merge CI.** This caused three batch holds
  on 2026-12-28 (`b-20261228-2000-79c4`). The fix belongs in the reapers, under the dispatch
  lock, and can use `pending_batch_dispatch_ids` from this plan. The earlier version of this
  plan included it.
- **The stale reaper can lose late edits when no brief is open.** It saves work before
  closing the pane, then force-removes the worktree without a lock or a second check. It also
  marks the record `reaped` when the removal fails (`b-20261228-2309-f339`).
- **`host_clean` removes offload workspaces without the dispatch lock.** It needs its own
  write set.
- **The three held batches** are a separate lead decision. Each member's work is already on
  `master`.
