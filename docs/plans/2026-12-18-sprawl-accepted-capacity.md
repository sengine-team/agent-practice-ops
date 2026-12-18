---
kind: plan
status: draft
created: 2026-12-18
last_verified: 2026-12-18
---

# Free Sprawl accepted-entry capacity without raising max_accepted

All 64 accepted entries in the Sprawl baseline can be retired without code changes, because every one of them is already declared by both module charters. Dropping their `accepted` markers leaves `agent-practice-sprawl check` output byte-for-byte unchanged. That frees 64 of the 70 slots in one baseline-only commit. Three small refactors then remove up to 10 of the underlying cross-module imports outright, so later grants need fewer markers.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** the accepted-cap section warns, a grant needs an accepted slot, or someone proposes raising `guardrails.max_accepted`.
- **Search terms:** accepted-cap, max_accepted, accepted regressions, baseline markers, edge grants, projects_root, preempt edges, dirty_report, sprawl capacity.

## The handoff figure is stale

Handoff `garden-sprawl-67162512b97a` reported 31 of 31 slots used. On master at `95774e5` the count is 64 of 70. The owner and lead raised `max_accepted` in steps to 70, and commit `eb31f8d` retired 114 stale edges, taking the count from 70 to 64. The count comes from `accepted_regression_count` in Sprawl 0.2.0 `guardrails/limits.py`: every baseline entry outside `exceptions` that carries an `accepted` field. All 64 are in the `edges` section.

## Why the markers can go

Every accepted edge's source module lists the target in `may_import`, and every target lists the source in `consumers`. The `edges` section has `warn` severity, and a declared edge raises no boundary finding. So the `accepted` field is now only a record of the original grant, and the grant text also lives in each entry's `reason`, in `sprawl-approvals.json` and in the brief IDs the reason cites.

Verified in this worktree: removing the `accepted` field from all 64 entries, keeping `value`, `reason` and `expires`, and rerunning `agent-practice-sprawl check` gave the same 191 lines and the same `107 fail, 779 warn` result as before. The baseline was then restored. 102 edge entries already carry `reason` and `expires` without `accepted`, so the demoted shape is one the baseline already uses.

Demoting is not a limit weakening: no budget, severity or guardrail changes, and each entry keeps its expiry, so expired grants still surface.

## Accepted entries and how each retires

Each row is one baseline key `source -> target : file`. Cost "marker" means a baseline-only edit with no code. Rows marked "refactor" can also lose the import itself in the bounded change named in the next section.

### projects_root leaf, grant b-20261213-1459-c4e2 (6 entries, expire 2027-03-13)

| Source | Target file | Retire by |
|---|---|---|
| dispatch | projects_root.py | marker |
| divisions | projects_root.py | marker |
| garden | projects_root.py | marker |
| isolation | projects_root.py | marker |
| prompts | projects_root.py | marker |
| release | projects_root.py | marker |

A leaf imported by six modules is the intended shape; keep the imports.

### plugin_scope split, grants b-20261213-1319-8909 and b-20261214-1957-ca74 (4 entries)

| Source | Target | File | Retire by |
|---|---|---|---|
| offload | plugin_scope | plugin_scope.py | marker |
| offload | plugin_scope | plugin_scope_launch.py | marker |
| leader_lifecycle | plugin_scope | plugin_scope_launch.py | marker |
| plugin_scope | divisions_io | divisions_io.py | marker |

### message_pointer split, ruling b-20261213-1513-2825 (1 entry)

| Source | Target | File | Retire by |
|---|---|---|---|
| message | message_pointer | message_pointer.py | marker |

### dirty_report, review b-20261213-1230-c91f and dispatch d-20261213-1255-4ace (5 entries)

| Source | Target | File | Retire by |
|---|---|---|---|
| clean | dirty_report | dirty_report.py | marker |
| cleanup | dirty_report | dirty_report.py | marker |
| dirty_report | divisions | briefs.py | marker, refactor A |
| dirty_report | divisions | divisions.py | marker, refactor A |
| dirty_report | divisions | divisions_match.py | marker, refactor A |

### cleanup and pane_tmp, grant b-20261214-0428-7500 (2 entries)

| Source | Target | File | Retire by |
|---|---|---|---|
| cleanup | pane_tmp | pane_tmp_guard.py | marker |
| cleanup | pane_tmp | pane_tmp_locks.py | marker |

### Single moves, grants of 2026-12-14 (2 entries)

| Source | Target | File | Retire by |
|---|---|---|---|
| dispatch | release | dispatch_release.py | marker |
| dispatch_worktree | codex_trust | codex_hook_trust.py | marker |

### host_pin step 2, grant b-20261215-1647-7c05 (3 entries, expire 2027-03-14)

| Source | Target | File | Retire by |
|---|---|---|---|
| desks | host_pin | host_pin_cli.py | marker |
| dispatch | host_pin | host_pin.py | marker |
| quota_select | host_pin | host_pin.py | marker |

### Garden detector, decision b-20261215-2019-bc5e (1 entry)

| Source | Target | File | Retire by |
|---|---|---|---|
| garden | garden_sprawl | garden_sprawl.py | marker |

### Preemption, decisions b-20261215-1809-eafb and b-20261215-2353-5e1f (17 entries, expire 2027-03-14)

| Source | Target | File | Retire by |
|---|---|---|---|
| cli | preempt | preempt_cli.py | marker |
| hook | preempt | preempt_hook.py | marker |
| dispatch_queue | preempt | preempt.py | marker |
| dispatch_queue | preempt | preempt_admission.py | marker, refactor B |
| dispatch_queue | preempt | preempt_format.py | marker, refactor B |
| dispatch_queue | preempt | preempt_store.py | marker, refactor B |
| dispatch_queue | preempt | priority.py | marker, refactor B |
| preempt | base | declare.py | marker |
| preempt | base | runs.py | marker |
| preempt | dispatch | dispatch_launch.py | marker |
| preempt | division_pause | division_pause.py | marker |
| preempt | divisions | divisions.py | marker |
| preempt | fleet | fleet.py | marker |
| preempt | rules | decide.py | marker |
| preempt | wake | wake.py | marker |

### Executor recovery, decision b-20261215-2241-5eb6 and grant b-20261216-2022-097b (8 entries)

| Source | Target | File | Retire by |
|---|---|---|---|
| cli | executor_recovery | executor_recovery.py | marker |
| clean | executor_recovery | executor_panes.py | marker; expires 2027-01-13, first to lapse |
| executor_recovery | decision_observation | decision_dialog.py | marker |
| executor_recovery | decision_observation | decision_scan.py | marker |
| executor_recovery | division_pause | division_pause.py | marker |
| executor_recovery | divisions | briefs.py | marker, refactor C |
| executor_recovery | divisions | divisions.py | marker, refactor C |
| executor_recovery | herdr_launch | herdr_launch.py | marker |

### Dashboard reads and actions, grants b-20261216-2018-e89d and b-20261216-2138-8c7f (9 entries, expire 2027-03-15)

| Source | Target | File | Retire by |
|---|---|---|---|
| dashboard_actions | base | runs.py | marker |
| dashboard_actions | decisions | decision_local.py | marker |
| dashboard_actions | landing | integrate.py | marker |
| dashboard_index | token_usage | token_usage.py | marker |
| dashboard_snapshot | decisions | decision_records.py | marker |
| dashboard_snapshot | dispatch_queue | dispatch_queue_store.py | marker |
| dashboard_snapshot | division_status | division_status_collect.py | marker |
| dashboard_snapshot | divisions | briefs.py | marker |
| dashboard_snapshot | list_views | decision_dashboard.py | marker |

### Recipe runner, decision b-20261216-0958-3d18 (3 entries, expire 2027-03-16)

| Source | Target | File | Retire by |
|---|---|---|---|
| recipe_exec | dispatch_queue | dispatch_queue_store.py | marker |
| recipe_exec | divisions | briefs.py | marker, refactor C |
| recipe_exec | divisions | divisions.py | marker, refactor C |

### Skeleton stall, grant b-20261216-2343-483e (5 entries, expire 2027-03-15)

| Source | Target | File | Retire by |
|---|---|---|---|
| skeleton_stall | handoffs | handoffs.py | marker |
| skeleton_stall | herdr_launch | herdr_launch.py | marker |
| skeleton_stall | units | ledger.py | marker |
| skeleton_stall | units | units.py | marker |
| skeleton_stall | wake | wake.py | marker |

Total: 6 + 4 + 1 + 5 + 2 + 2 + 3 + 1 + 15 + 8 + 9 + 3 + 5 = 64 entries.

## Optional refactors that remove imports

These shrink the edge graph itself. None is needed to free capacity.

- **A. dirty_report reaches divisions through one file.** `dirty_report.py` (131 lines) imports three files of `agent_ops.divisions` to resolve a repo to a division and file a brief. If one `divisions` file can serve both lookups, import only that one and remove up to 2 of 3 edges; confirm by reading the call sites first. About 20 changed lines in `dirty_report.py` and its test.
- **B. dispatch_queue reads preemption through `preempt.py` only.** `dispatch_queue` imports five `preempt` files. Re-export the four helpers it uses from `preempt.py`, removing 4 edges. About 15 lines in `preempt.py` and the `dispatch_queue` import sites. Check `preempt.py` stays under its function and file complexity limits.
- **C. One brief-filing entry for recipe_exec and executor_recovery.** Both import `briefs.py` and `divisions.py` to file a brief for a division. If `briefs.py` already offers a call that resolves the division itself, use only it, removing 2 edges; otherwise skip, since adding a new helper is out of a docs-only scope. About 10 lines each.

Together A, B and C remove up to 10 edges; they do not need a design dispatch but each needs its own `just ci` run.

## Order

1. **Demote all 64 markers in one baseline-only commit.** Remove the `accepted` field, keep `value`, `reason` and `expires`. Rerun `agent-practice-sprawl check` and diff against the pre-change output; any difference aborts. Cite this plan and the original grant IDs in the commit message. Result: 0 of 70 used. The lead approves under the routine `edge` remit; no owner decision is needed because nothing is weakened.
2. **Watch the 2027-01-13 expiry** of `clean -> executor_recovery : executor_panes.py`. It is the first entry to lapse; renew or remove the import before then.
3. **Run refactors B, A, then C** in that order, by edges removed per line changed. Each one deletes its baseline entries in the same commit.
4. **Leave `max_accepted` at 70.** After step 1, propose lowering it toward the new use, for example to 20, so the cap means something again. Lowering a cap is a tightening, which the lead can do.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
|---|---|---|---|---|
| New modules or packages | 0 | 0 | 0 | Baseline edit and small import changes only. |
| New external services or daemons | 0 | 0 | 0 | None. |
| New protocols or wire formats | 0 | 0 | 0 | The demoted entry shape already exists in the baseline. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Refactor B re-exports existing helpers. |
| New lines, estimated | 0 | 0 | 0 | Docs only. Later refactors change about 55 lines net. |

## Library search

not needed: this is bookkeeping inside the repo's own Sprawl baseline.

## Out of scope

This plan does not edit `agent-practice-sprawl.toml` or `.agent-practice-sprawl/baseline.json`. It does not touch the 107 failing findings `check` reports on master, which are separate from the accepted cap.
