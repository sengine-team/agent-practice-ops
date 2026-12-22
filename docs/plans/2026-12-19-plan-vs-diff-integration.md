---
kind: plan
status: implemented
created: 2026-12-19
last_verified: 2026-12-21
---

# Check landed diffs against plan budgets and dispatch build scopes

Agent Ops should run two new checks when work lands. At dispatch merge it should compare a `--scope docs-only` or
`--scope existing-module-fix` branch with its diff. At run end it should compare a plan's budget figures with what
merged, by calling Sprawl's `plan-reconcile`. The scope check needs nothing from Sprawl and ships first, in report-only
mode. A separate decision after the report-only proof governs any enforcement work and activation. The run-end check
stays blocked until the installed Sprawl has `plan-reconcile`. This plan is the design; each unit below is its own
build dispatch.

This revision addresses review `b-20261220-0053-32d1` of commit `4a64abf` and preserves the earlier decisions from
review `b-20261219-2032-75ce`.

## Agent Index

- **Kind:** plan
- **Status:** implemented
- **Read when:** implementing or changing the dispatch build-scope check, its report-only mode and false-report count,
  the `scope` field on dispatch worktree records, or the run-end `plan-reconcile` call.
- **Search terms:** plan-vs-diff reconcile, plan-reconcile, build scope, docs-only, existing-module-fix, scope versus
  diff, build-scope rule, scope report, false scope report, agent instruction files, fitness function 3.

## Why this is needed

Brief `b-20261219-2018-8cb9` checked fitness function 3 from `b-20261212-1112-ea59`. Agent Ops already stops a run unit
from landing files outside its scope. Two gaps remain:

1. A single dispatch built with `--scope docs-only` or `--scope existing-module-fix` is never checked against its
   diff. The scope only appears as a sentence in the worker's prompt.
2. Nothing compares a plan's Complexity budget, Module budgets and Sprawl budget impact figures with what landed.

## What exists today

File evidence was read at branch tip `562d3ca`. The review re-checked the first four items.

- **Build scope at dispatch.** `dispatch_overlap.BUILD_SCOPES` (`dispatch_overlap.py:107`) is
  `("existing-module-fix", "docs-only")`. `validate_build_metadata` (`dispatch_overlap.py:128`) requires exactly one of
  `--design` or `--scope` in build mode and checks only the name. The `--scope` help text, "documentation-only change"
  (`dispatch_overlap.py:124`), is the only definition of `docs-only`. This plan defines the paths the check reports.
- **Where the scope goes.** `dispatch_context.py:106` turns the scope into prompt text. Nothing else reads it.
- **The merge path cannot see it.** `DispatchWorktree` (`dispatch_worktree_store.py:30`) has no `scope` or `design`
  field. Records are built in `dispatch_worktree.py:112`, `dispatch_worktree_store.py:123` and
  `offload_return_git.py:77`. `before_other_refusals` (`dispatch_worktree_gate.py:90`) already lists the branch diff
  with `_diff_paths` to refresh the `protected-config` and `path-churn` holds, That helper compares `target...tip` for
  the existing holds. The scope check needs a separate diff.
- **Config is not covered.** `config_guard` holds `justfile`, `agent-verify.toml`, `agent-practice-sprawl.toml` and
  other verification inputs with a lead `protected-config` hold. `agent-ops-guard.toml` is not in its own list, so a
  docs-only branch that edits it merges today with no hold.
- **Rule modes exist.** `config.Config.mode(rule)` (`config.py:120`) returns `observe` or `enforce` per rule, set
  under `[rules]` in `~/.config/agent-ops/config.toml`. The owner's config sets no `[rules]` entries, so every rule
  observes.
- **Lead holds exist.** `merge-holds.md` describes lead-authority holds such as `protected-config` and `path-churn`,
  released with `agent-ops hold release`.
- **Run end.** `run_completion.close_finished` (`run_completion.py:63`) closes a run when no landing is pending and no
  claim is live. It runs no post-landing measurement.
- **Run unit boundary.** `integrate._outside` (`integrate.py:424`), `integrate._refused` (`integrate.py:494`) and
  `landing_scope.verify_module_scope` (`landing_scope.py:125`) cover run units only.
- **Plugin scope is a different thing.** `plugin_scope.py:52` also uses the name `docs-only`, for which plugins a
  worker loads. It does not limit which files a worker may change.

## The Sprawl dependency

Sprawl plan `docs/plans/2026-12-19-plan-vs-diff-reconcile.md` was revised at `d4e6df03` and merged to Sprawl `master`
as `07d1769d`. It is still `draft`. Review `b-20261219-2027-8eec` found its first unit not ready to dispatch. The
installed `agent-practice-sprawl` has no `plan-reconcile` subcommand; running it reports `invalid choice`.

The revised command contract that Agent Ops will call:

- `agent-practice-sprawl plan-reconcile PLAN --base REV [--head REV] [--format json]`. `--base` is required and has no
  default. Agent Ops passes the plan's approval commit, not the run's base.
- JSON on stdout with `plan`, `base`, `head`, `rows` and `result`. Each row has `item`, `planned`, `limit`, `measured`
  and `state`. `result` is `ok`, `over` or `unreadable`.
- Exit 0 is `ok`, 1 is `over`, 2 is a usage error, and 3 is `unreadable`.
- Rows Sprawl cannot measure are `not measured`, never a pass.
- Sprawl's rollout step 2 has Agent Ops file an `info` brief for `over`, treat exit 2 as an Agent Ops bug, and file an
  `info` brief for exit 3, with no hold.

Agent Ops must not import `agent_practice_sprawl.planfit`. It calls the command through `sprawl_api.sprawl_command()`
(`sprawl_api.py:67`) and decodes only the fields above. If Sprawl changes the contract before it ships, the
`run-reconcile` unit is revised to match before it is dispatched.

## What each build scope allows

A path is checked against the diff between the record's `base_commit` and the branch tip. Renames count both the old
and the new path.

### `docs-only`

A `docs-only` branch may change only documentation that no agent reads as instructions.

Allowed:

- `*.md` files, except those excluded below.
- Under `docs/`, text and markup files ending in `.txt`, `.rst`, `.adoc` or `.mdx`.
- Under `docs/`, diagrams and renders ending in `.puml`, `.iuml`, `.mmd`, `.dot`, `.svg`, `.png`, `.jpg`, `.jpeg`,
  `.webp`, `.gif` or `.pdf`.

Excluded, even when the name ends in `.md` or sits under `docs/`:

- **Agent instruction files.** Any file named `AGENTS.md`, `CLAUDE.md`, `CLAUDE.local.md`, `GEMINI.md`,
  `AGENT-PRACTICE-DOCS.md` or `SKILL.md`, at any depth.
- **Agent plugin and harness trees.** Anything under `skills/`, `hooks/`, `agents/`, `commands/`, `.claude/`,
  `.codex/`, `.agents/` or `.grok/`, at any depth. In this repo that covers `plugin/skills/**` and `plugin/hooks/**`.
- **Config.** Any path `config_guard` denies, and any file ending in `.toml`, `.json`, `.yaml`, `.yml`, `.ini` or
  `.cfg`, plus `justfile`. This includes `agent-ops-guard.toml`. Most of these are already outside `docs-only` because
  they are not Markdown; the rule names them so a file such as `docs/config.toml` is still refused.

The built-in lists are fixed in code. A repo cannot narrow them. This first version has no repo setting to widen the
allowed list; a repo that needs one asks for it in a later plan.

Each refused path carries one reason. Apply `agent-instruction` first, then `config`, then `not-docs` if the path fails
the allowlist.

### `existing-module-fix`

An `existing-module-fix` branch may change the source and tests of one existing Sprawl module, plus `docs-only` paths.
It is refused when the diff:

- touches source or tests of more than one module (`multi-module`),
- adds a `[[module]]` row to `agent-practice-sprawl.toml` (`new-module`),
- changes a path no module owns (`unowned`), or
- changes an agent instruction file or config as defined for `docs-only` (`agent-instruction`, `config`).

For `agent-practice-sprawl.toml`, use `new-module` when comparing the base and tip shows a new module row. Otherwise
use `config`. Agent instruction exclusions take precedence over generic config exclusions, and both exclusions take
precedence over ownership checks.

The module map comes from `landing_scope` reading the toml at `base_commit`, the same way it checks run units. A repo
with no Sprawl config cannot be checked for this scope; the result is `not-checked` with reason `no-module-map`.

## Design: build-scope check at dispatch merge

### The check

1. **Record the scope.** `DispatchWorktree` gains `scope: str = ""` and `design: str = ""`, written where a build
   dispatch creates its record. Old records load with empty values. An empty scope means a `--design` or legacy build,
   and the check skips it with no entry.
2. **Classify paths.** A pure function, `outside_build_scope(scope, paths, module_map) -> list[Outside]`, returns each
   refused path with its reason. In s5, pass the base module map and the added module rows as inputs. The merge caller
   reads and compares the files. The classifier reads no files and runs no Git.
3. **Run it at merge.** In `before_other_refusals`, after the existing hold diff succeeds and before the gate brief is
   read, list paths with a separate two-endpoint Git diff from the recorded `base_commit` to the resolved full tip SHA.
   Include both sides of renames. Leave the existing `target...tip` diff and its failure behavior in place for the
   existing holds.

### Report-only first

The new `build-scope` rule stays in `ALWAYS_OBSERVED` through the report-only rollout. Both a global `mode = "enforce"`
and an explicit rule setting leave it in observe mode during that rollout. Start with `docs-only`. Until s5 ships,
record `existing-module-fix` as `not-checked` with reason `classifier-unavailable`.

- Record `in-scope`, `outside`, or `not-checked` for each scoped tip that reaches the check. Failure to list the
  separate scope diff gives `not-checked` with reason `scope-diff-unavailable`. An unreadable module map after s5 gives
  `not-checked` with reason `no-module-map`.
- For an `outside` result, file an `info` brief for the owning division titled
  `scope report: <dispatch id> changed paths outside <scope>`. Include the full tip SHA, each path and reason, and the
  verdict command. Scope reporting leaves the existing merge decision in force.
- If evidence lookup or append fails, log the failure with the dispatch ID and tip and continue through the existing
  merge path. File the brief only after the evidence is durable. If brief creation fails, keep the evidence, log the
  failure, and continue through the existing merge path. These failures create no decision brief, blocker brief, or
  hold.

Use the dispatch ID and full tip SHA together as the idempotency key. On a later merge attempt, reuse the existing
evidence for that key. Retry a failed append if the evidence is still absent. If an outside report still lacks a brief,
look up the same key before retrying delivery so a brief created before an interrupted write is reused. Serialize the
lookup and creation or use an idempotent write so overlapping attempts produce one check entry and at most one brief. A
changed tip gets its own report. If the dispatch lands before a retry, the missing evidence or brief remains a logged
reporting failure.

### Evidence fields

Each check appends one entry of kind `scope-check` with `ledger.append` to
`${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/scope-checks/ledger.jsonl`. It reuses the ledger entry shape, so no
new format is added. Fields:

| Field | Meaning |
| --- | --- |
| `dispatch_id` | The dispatch, such as `d-20261219-2032-ee93`. |
| `division`, `repo`, `branch` | From the record. |
| `base_commit` | The record's base. |
| `tip` | The full branch-tip SHA that was checked. |
| `scope` | `docs-only` or `existing-module-fix`. |
| `mode` | `observe` or `enforce` at check time. |
| `result` | `in-scope`, `outside` or `not-checked`. |
| `reason` | For `not-checked`, why, such as `no-module-map`. Empty otherwise. |
| `outside` | A list of `{path, reason}` for each refused path. |
| `path_count` | How many paths the diff listed. Empty when the diff was unavailable. |
| `brief_id` | The report brief ID, if available. Record the delivery against the same key once the brief exists. |

Store brief delivery separately from the check entry so a retry can record the brief ID without appending a second
check entry.

### Counting false reports

The lead records a verdict on each `outside` report with
`agent-ops scope verdict <dispatch id> --tip <full SHA> correct|false [--note TEXT]`. Require an existing `outside`
entry for that dispatch and tip. Reject a verdict for any other pair. Append a `scope-verdict` entry with the dispatch
ID, reported tip, verdict, note and caller. Count the latest verdict per pair. A dispatched worker cannot record a
verdict, the same rule that stops a worker from releasing a lead hold.

The garden report's Sprawl section shows, for the last 30 days:

- checked tips (`in-scope` or `outside`) by scope, counted once per dispatch and tip even if they never landed;
- `outside` reports, and how many the lead marked `correct`, marked `false`, or left without a verdict;
- the false-report rate, `false / (correct + false)`, printed with both counts so a small sample is visible;
- `not-checked` entries, by reason.

Use the check timestamp for the 30-day window and join verdicts by dispatch ID and tip. Show `no verdicts yet` when no
report in the window has a verdict. The later enforcement decision can use these counts and reports. This plan sets no
threshold or waiting period.

## Design: plan-budget reconcile at run end

This part waits on Sprawl. Do not dispatch it until the installed `agent-practice-sprawl` lists `plan-reconcile` and
the command matches the contract above.

1. **Find the plan.** A run's approved plan and its approval commit are already known (`integrate._approved`,
   `integrate.py:221`). Reconcile only plans with at least one of the three budget sections.
2. **Call Sprawl.** In `close_finished`, before the run is marked closed, run
   `plan-reconcile PLAN --base <approval commit> --head <integration tip> --format json` with a timeout. Write the JSON
   to the run's ledger as kind `plan-reconcile`.
3. **Act on the exit code.**
   - 0: record it and close the run.
   - 1: close the run and file one `info` brief for the owning division, listing each row over its limit. The work has
     already merged, so blocking the close would only hide the result.
   - 2: record it, close the run, and file one `blocker` brief in the `agent-practice` division saying Agent Ops
     called the command wrongly.
   - 3: file an `info` brief saying the plan could not be read, and close the run.
   - Command missing, timeout, or JSON that does not decode: record `not measured` and close the run, with no brief.
     The garden report counts these.
4. **Garden report.** Count `over` and `not measured` runs in the same Sprawl section as the scope counts.

The reconcile never reverts work and never holds a merge. Making `over` hold a run's close is Sprawl rollout step 3 and
needs its own decision brief.

## Units

Each unit is one `--design` build dispatch and one commit, and can be reverted with `git revert`. New tests go in a new
test file, `plugin/tests/test_dispatch_scope.py`, so `tests.dispatch_worktree` (1050 lines measured with `wc` at
`562d3ca`) does not grow. The classifier landed in `612e41a` as `agent_ops.build_scope`, with test module
`tests.build_scope`, so s2, s3 and s5 name that charter. The provisional name `agent_ops.dispatch_scope` was already
taken. In s1 and s4, `unassigned` stands for code that had no approved charter when this plan was written. A unit naming
`unassigned` stays held until its execution copy names the module.

Each `check` runs the unit's own tests plus every test file that imports a module the unit changes, as
`agent-practice-sprawl plan-lint` found them at `562d3ca`. Re-run plan lint before dispatching a unit and add any newly
reported files.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| s1 | Record `scope` and `design` on build dispatch worktree records | agent_ops.dispatch_worktree, agent_ops.dispatch, unassigned | | yes | `just test plugin/tests/_dispatch_queue_helpers.py plugin/tests/test_dispatch_admission.py plugin/tests/test_queue_parallel.py plugin/tests/test_dispatch_queue_storage.py plugin/tests/test_merge_hold_retirement.py plugin/tests/test_queue_claims.py plugin/tests/test_quota_fallback.py plugin/tests/test_quota_floor.py plugin/tests/test_verification_gates.py plugin/tests/test_verification_batch.py plugin/tests/test_verification_batch_recovery.py plugin/tests/test_verification_push.py plugin/tests/test_cleanup_races.py plugin/tests/_worktree_merge_helpers.py plugin/tests/test_parallel_integration.py plugin/tests/test_worktree_gate.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_offload_return.py plugin/tests/test_desks.py plugin/tests/test_dispatch_queue.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_interactive.py plugin/tests/test_merge_holds.py plugin/tests/test_pane_tmp.py plugin/tests/test_projects_root.py plugin/tests/test_quota_select.py plugin/tests/test_sidecars.py plugin/tests/test_sprawl_approvals.py plugin/tests/test_stop_defer.py plugin/tests/test_codex_config.py plugin/tests/test_ready_work_independent.py plugin/tests/_clean_helpers.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_release.py plugin/tests/test_folder_trust.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_guards.py plugin/tests/test_host_spread.py plugin/tests/test_integrate.py plugin/tests/test_message_pointer.py plugin/tests/test_offload.py plugin/tests/test_offload_default.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_schedule.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pipeline.py plugin/tests/test_plugin_scope.py plugin/tests/test_preempt.py plugin/tests/test_relabel.py plugin/tests/test_token_usage.py` |
| s2 | Classify `docs-only` paths, with the instruction and config exclusions | agent_ops.build_scope | | no | `just test plugin/tests/test_dispatch_scope.py plugin/tests/test_ready_work_independent.py plugin/tests/test_dispatch_worktree.py` |
| s3 | Report-only check at dispatch merge: `build-scope` rule, evidence entry, `info` brief | agent_ops.dispatch_worktree, agent_ops.build_scope | s1, s2 | no | `just test plugin/tests/test_merge_hold_retirement.py plugin/tests/test_verification_gates.py plugin/tests/test_verification_batch.py plugin/tests/test_verification_batch_recovery.py plugin/tests/test_verification_push.py plugin/tests/test_cleanup_races.py plugin/tests/_worktree_merge_helpers.py plugin/tests/test_parallel_integration.py plugin/tests/test_worktree_gate.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_merge_holds.py plugin/tests/test_config.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_stop_defer.py plugin/tests/test_ready_work_independent.py plugin/tests/_clean_helpers.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_release.py plugin/tests/test_folder_trust.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_guards.py plugin/tests/test_integrate.py plugin/tests/test_message_pointer.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pipeline.py plugin/tests/test_preempt.py plugin/tests/test_token_usage.py` |
| s4 | Lead verdicts and the false-report count in the garden Sprawl section | agent_ops.cli, agent_ops.garden_sprawl, unassigned | s3 | no | `just test plugin/tests/_claims_helpers.py plugin/tests/_decision_helpers.py plugin/tests/_unit_integration_helpers.py plugin/tests/recipe_runner/test_recipe_exec.py plugin/tests/test_artifact_store.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_brief_audit.py plugin/tests/test_brief_reconcile.py plugin/tests/test_brief_self_echo.py plugin/tests/test_build_monitor.py plugin/tests/test_chat.py plugin/tests/test_claims.py plugin/tests/test_cleanup.py plugin/tests/test_cli.py plugin/tests/test_codex_config.py plugin/tests/test_consolidate.py plugin/tests/test_consolidate_gate.py plugin/tests/test_decision_dashboard.py plugin/tests/test_decision_queue.py plugin/tests/test_desks.py plugin/tests/test_dispatch.py plugin/tests/test_dispatch_admission.py plugin/tests/test_dispatch_preview.py plugin/tests/test_dispatch_queue.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_divisions.py plugin/tests/test_executor_recovery.py plugin/tests/test_fleet.py plugin/tests/test_garden.py plugin/tests/test_garden_determinism.py plugin/tests/test_garden_sprawl.py plugin/tests/test_guards.py plugin/tests/test_handoffs.py plugin/tests/test_host_clean.py plugin/tests/test_host_pin.py plugin/tests/test_inbox_cutover.py plugin/tests/test_inbox_hooks.py plugin/tests/test_integrate.py plugin/tests/test_layout_auto.py plugin/tests/test_leader_guard.py plugin/tests/test_merge_holds.py plugin/tests/test_message.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_mode_gate.py plugin/tests/test_offload.py plugin/tests/test_offload_default.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_schedule.py plugin/tests/test_offload_sync.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_owner_direct.py plugin/tests/test_pause_resume_notices.py plugin/tests/test_pipeline.py plugin/tests/test_plan_reports.py plugin/tests/test_plugin_scope.py plugin/tests/test_prebrief_audit.py plugin/tests/test_preempt.py plugin/tests/test_proposed_briefs.py plugin/tests/test_quota_select.py plugin/tests/test_ready_work.py plugin/tests/test_ready_work_independent.py plugin/tests/test_reconcile.py plugin/tests/test_relabel.py plugin/tests/test_release_fleet.py plugin/tests/test_release_inspect.py plugin/tests/test_release_transport.py plugin/tests/test_rotation_guard.py plugin/tests/test_skeleton_stall.py plugin/tests/test_spawn.py plugin/tests/test_sprawl_grant.py plugin/tests/test_standing_desk.py plugin/tests/test_stop_defer.py plugin/tests/test_summary.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py plugin/tests/test_transcript_archive.py plugin/tests/test_units.py plugin/tests/test_usage_breakdowns.py plugin/tests/test_verification_contract.py plugin/tests/test_verification_full.py plugin/tests/test_verification_links.py plugin/tests/test_verification_run.py` |
| s5 | Classify `existing-module-fix` paths with the module map | agent_ops.build_scope, agent_ops.module_scope | s2 | no | `just test plugin/tests/test_plan_reports.py plugin/tests/test_dispatch_scope.py plugin/tests/test_ready_work_independent.py plugin/tests/test_modules.py plugin/tests/test_scope_gate.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_integrate.py` |

s5 can ship before or after s3 and s4. Once both s3 and s5 land, new `existing-module-fix` tips receive classified
reports. Earlier entries retain their recorded result.

### Enforcement requires a later decision

Keep s6 out of the dispatchable units. After the report-only proof, record a separate decision on whether to build
enforcement. Verify the applicable authority for persistent rule activation at that time. Lead authority to release an
individual hold does not authorize a live config change.

If approved, s6 would add an explicit `build-scope = "enforce"` rule that opens a lead hold for `outside` or
`not-checked` results. Releasing the hold lets the dispatch proceed through the existing merge checks. A later tick
updates an open hold with the current tip's paths or reason and leaves a released hold closed. Activation requires its
own explicit rule setting and authorization.

### Units that wait on Sprawl

These rows stay out of `## Units` until the installed Sprawl has `plan-reconcile`. The lead then moves them in, re-runs
plan lint, and dispatches.

| id | title | modules | depends_on | check |
| --- | --- | --- | --- | --- |
| r1 | Call `plan-reconcile` at run close, record it, and brief by exit code | agent_ops.claims, agent_ops.module_scope | installed Sprawl `plan-reconcile` | `just test plugin/tests/test_run_completion.py` and a new reconcile test file |
| r2 | Count `over` and `not measured` runs in the garden Sprawl section | agent_ops.garden_sprawl | r1, s4 | `just test plugin/tests/test_garden_sprawl.py` |

## Test budgets

Lines are estimates for review, not caps. Each unit's tests are written first and must fail before the change.

| Unit | Source lines | Test lines | Tests that must exist |
| --- | --: | --: | --- |
| s1 | 30 | 50 | A `--scope docs-only` build writes `scope` to the record; a `--design` build writes `design`; a record saved without either field loads with empty values; an offload return keeps the fields. |
| s2 | 70 | 110 | Plain `.md` files and the text, diagram and image extensions listed under `docs-only` pass in their allowed locations. `docs/tool.py` fails with `not-docs`. Each excluded instruction name fails at the root and nested, with reason `agent-instruction`. `plugin/skills/x/README.md`, `plugin/hooks/a.md` and `.claude/commands/c.md` fail. `docs/config.toml`, `agent-ops-guard.toml` and `justfile` fail with `config`. A `.py` file fails with `not-docs`. A rename into `docs/` from `src/` fails on the old path. |
| s3 | 90 | 140 | A diverged target proves the recorded-base diff is independent of the hold diff. An outside tip records every field and files one info brief with its full SHA and refused paths. An in-scope tip records evidence only. A legacy record skips the check. A missing classifier or failed scope diff records the specified reason and preserves merge eligibility. A failed hold diff keeps its existing pending behavior. Evidence lookup, append and brief failures preserve merge eligibility. Same-tip retries reuse evidence and recover missing delivery without duplicates, including after an interrupted write. A new tip gets new evidence and report. Global and explicit rule settings still observe. |
| s4 | 80 | 110 | Only an authorized caller can judge a reported outside tip. Unknown dispatches, unknown tips and tips without an outside result are refused. Two reported tips of one dispatch can receive separate verdicts. The garden fixture includes an unlanded tip and verifies the 30-day window, one count per dispatch and tip, latest-verdict counts and rate, and `no verdicts yet` when there are none. |
| s5 | 60 | 100 | One module plus docs passes. Two modules give `multi-module`. Adding a module row gives `new-module` ahead of `config`. Editing the same file without adding a row gives `config`. An unowned path gives `unowned`. An excluded instruction file gives `agent-instruction`. A missing module map gives `not-checked` with reason `no-module-map`. |
| s6 | 60 | 110 | With `build-scope = "enforce"`, an outside diff opens one lead hold and does not merge; release lets the next tick merge; a released hold is not reopened; an open hold's detail follows the tip; `not-checked` holds with a brief. Without the entry, nothing holds. |
| r1 | 120 | 140 | A fake `agent-practice-sprawl` on `PATH` returns each of exits 0 to 3, bad JSON, and a timeout; each gives the ledger entry and brief listed above. With no command, the run closes with `not measured`. The call passes the approval commit as `--base`. |
| r2 | 30 | 50 | Counts from a fixture run ledger. |

Totals: s1 to s5 are about 330 source and 510 test lines. The deferred s6 adds an estimated 60 source and 110 test
lines. r1 and r2 add about 150 source and 190 test lines.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation adds one module, `agent_ops.dispatch_scope`
with its test module, one CLI subcommand, `agent-ops scope verdict`, and one rule name, `build-scope`. It adds no
service. The evidence store reuses the ledger entry shape.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Design only; `agent_ops.dispatch_scope` is budgeted for implementation above. |
| New external services or daemons | 0 | 0 | 0 | Both checks run inside existing merge and close paths. |
| New protocols or wire formats | 0 | 0 | 0 | Evidence uses `ledger.jsonl` entries; Sprawl owns the `plan-reconcile` JSON. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One pure classifier, one subcommand and one subprocess call. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: path classification uses `fnmatch` globs, the module map comes from `landing_scope`, config denial comes
from `config_guard`, and budget measurement belongs to Sprawl's `plan-reconcile`.

## Verification

- Each unit passes its `check` command and `just ci` before its gate brief.
- **Live proof of report-only.** After s3 is installed, dispatch a `docs-only` worker on a scratch repo. Change
  ordinary Markdown, a nested `SKILL.md`, a `docs/config.toml`, and a Python file. Confirm the existing checks permit
  the merge, one `info` brief lists the three refused paths and their respective reasons, and the evidence captures the
  recorded base and full branch tip. Record the dispatch ID, full tip SHA, brief ID, and evidence entry in the s3 gate
  brief.
- **Live proof of enforcement, if approved later.** Use a scratch config with the explicit rule and repeat the scratch
  dispatch. Confirm it holds until released.

## Rollout

1. Ship s1, s2 and s3. Start with `docs-only` reporting.
2. Ship s4 for tip-specific verdicts and garden counts. Ship s5 to enable `existing-module-fix` classification.
3. Review the report-only proof before deciding whether to build s6. Verify authority separately before any persistent activation.
4. After Sprawl installs `plan-reconcile` and its contract is verified, move r1 and r2 into `## Units` and dispatch them.

## Decisions taken from review `b-20261219-2032-75ce`

- `docs-only` does not include config or agent instruction files. Config is not documentation, and `SKILL.md`,
  `CLAUDE.md` and `AGENTS.md` change agent behavior.
- The scope units get their own dispatches now, ahead of Sprawl. `docs-only` ships first and `existing-module-fix` is
  a separate unit.
- The check starts report-only and records enough evidence to count false reports. That evidence informs a separate
  enforcement decision with no fixed waiting period.
- The run-end reconcile depends on Sprawl's delivery and is not dispatched before it.
