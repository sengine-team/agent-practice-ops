---
kind: plan
status: draft
created: 2026-12-14
last_verified: 2026-12-14
---

# Tiered verification for Agent Practice dispatches

<!-- markdownlint-configure-file {"MD013":{"tables":false}} -->

Run scoped checks before merging eligible changes. Run the full gate once per
batch on master and require a green result for the exact install or release commit.

## Agent Index

- **Kind:** plan
- **Status:** draft; execution waits for the new module's charter grant
- **Read when:** changing dispatch verification, merge admission, or the Builds
  verification handoff.
- **Search terms:** tiered verification, scoped CI, gate brief, batch CI,
  exact commit, owner directive h-20261214-1018-d8b8,
  agent_ops.verification charter.

## Execution waits until the new module is chartered

Do not dispatch any unit of this plan yet. The work needs a new Sprawl
module, `agent_ops.verification`. Under owner ruling `b-20261215-0019-6c56`,
the division lead approves an expert-recommended new module with
independent expert review; no owner answer is required.
`sprawl_scopes` refuses a delegated grant that names a module not yet in
`agent-practice-sprawl.toml`. The proposed charter is in
[The proposed agent_ops.verification charter](#the-proposed-agent_opsverification-charter).

Execution may start when all of these hold:

1. The lead, with independent expert review, approves the charter, its 740-line cap, its three imports and
   its four consumers.
2. The lead grants the ten existing-module raises and the four new import
   edges listed under [Budget raises and import edges by unit](#budget-raises-and-import-edges-by-unit),
   with independent expert evidence.
3. The execution copy of this plan replaces `unassigned` with
   `agent_ops.verification` in the Units table. Plan lint accepts that name
   only after the module is declared.

## Goal

The current build prompt requires `just ci` for every dispatch worktree.
The merge check looks for a phrase in a brief. It does not check the diff or
commands. Owner directive `h-20261214-1018-d8b8` asks to keep full coverage
while removing repeated full-suite runs for routine changes.

## Architecture

Standalone build dispatches merge through `cmd_tick_dispatches` in
`cli_parallel.py` and `dispatch_worktree.integrate_completed`. The brief
selector, `gate_readiness`, lives in `dispatch_worktree_target.py`. The
report store is `dispatch_worktree_store.py`. For plan units,
`dispatch._integrate_done` calls `integrate.integrate` and lands units on
`run/<id>/integration`. Both merge paths need the same verification policy.

A new module, `agent_ops.verification`, owns diff classification, recipe
resolution, check evidence and batch state. Its command parser and handler
live in `verification_cli.py`, so `agent_ops.cli` only registers them.
`agent_ops.dispatch_worktree`, `agent_ops.landing` and `agent_ops.release`
call into it. It imports only `agent_ops.tools`, `agent_ops.divisions` and
`agent_ops.module_scope`. None of those reach the four callers, so the edges
form no cycle. The callers keep their merge, landing and release logic.

Keep unit integration off master. Submit the completed run tip through the
existing authorized landing path as one batch member and verify its
aggregate diff. For the pilot, wrap that tip in a normal build dispatch if
the run has no other registered landing path. Direct unit integration keeps
the approved run checks and does not count as landing a batch on master.

## Tech Stack

Reuse Python, Git, just, pytest, Agent Practice Docs, Agent Practice Sprawl,
Markdown lint, and the existing build queue and Ops ledgers.

## Global Constraints

Keep explicit holds, run and unit authorization, and exact-commit release
grants. Preserve isolated install checks and the no-hot-reload rule.
Enable scoped gates only on repositories that opt in. Do not grow
`agent_ops.dispatch`: `dispatch_context.py` already calls
`dispatch_worktree.build_note` and `dispatch_worktree.worktree_env`, so
prompt and environment changes land in `agent_ops.dispatch_worktree`.

## How the diff selects a tier

Resolve the recorded dispatch or unit base, the candidate commit, and the
current target commit. Require the base to be an ancestor of both tips.
Enumerate the base-to-candidate changes with NUL-delimited Git output and
rename detection disabled. Classify both paths of a rename as a deletion
and an addition. Read file modes as well as paths.

Read `agent-ops-verification.toml` and `agent-practice-sprawl.toml` from
the target commit. The tier policy declares a version, docs path
allowlist and exclusions, eligible implementation paths by Sprawl
module, any cross-module test associations, and the path and line
limits. It also names the fixed check recipes, required full-gate
profile, and batch cap. A missing policy keeps a repo on full until it
enrolls. Hold an enrolled repository if its policy is invalid or uses an
unsupported version. A policy change itself requires full verification.
Use the stricter tier from the candidate diff and the prospective merge relative
to the target. Hold if the policy or a clean merge preview is unavailable.
On target drift, recompute the recipe and require fresh evidence if a
verification input, test mapping, or affected file changed.

| Tier | Eligibility | Required commands from the repository root |
| --- | --- | --- |
| `docs` | Regular Markdown under `docs/`, including plans. Exclude packaged skills, examples consumed by tests, and workflow inputs. | `just docs-scoped` |
| `localized` | At most one production Sprawl module and its explicitly associated tests. Up to five paths and 100 added plus deleted lines, including any eligible docs. No change to a name another module imports. | `just lint typecheck agent-practice-sprawl`, then `just test <resolved pytest paths...>`. Run `just docs-scoped` if the diff includes eligible docs. |
| `full` | Every other valid diff, including ambiguous ownership or missing test coverage. | `just ci` |

Localized code must be ordinary Python source or a mapped Python test.
Use Sprawl's path and test-matching rules from the target. The global
`growth.tests` patterns identify tests. Several Ops suites are in separate
`tests.*` modules while the production module has an empty `tests` list.
Keep those modules on full until a reviewed association links them to the
existing `tests` entries. A test-only change needs an unambiguous association
with one eligible production module. Pilot with an internal formatting
path in `agent_ops.summary`, whose Sprawl entry maps to
`plugin/tests/test_summary.py`. Approve the exact path after replaying
the callers' contract tests. Review any unmapped contract surfaces before
adding more paths.

### A changed name that another module imports sends the diff to full

The classifier decides a public contract change by rule, not by judgment.
Parse every Python file outside the changed module at the target with `ast`
and collect the names it imports from each changed file. Map each such
name to its top-level definition's line range at the base. If any diff hunk
overlaps one of those ranges, or deletes or renames the name, the diff is
`full`. The rule needs no allowlist and errs toward full.

Expand the mapped selectors to sorted, unique pytest paths. Include the
mapped tests for contracts that the module depends on. Also include the
mapped tests of every direct consumer that Sprawl lists for the changed
module. Require at least one collected test and a successful run. Shared
fixtures, tooling, policies, hooks, CI, dependency, installer, and release
changes go to full. So do symlinks, gitlinks, binary files, and executable
mode changes.

Define `just docs-scoped` to run Markdown lint on changed Markdown that
still exists, `just docs`, `agent-practice-sprawl plan-lint --root .`, and
`just agent-practice-sprawl`. Set a repository-local Markdown configuration
and use the existing Markdown linter toolchain. Use a disposable Git clone
and point its comparison ref at the recorded base. Sprawl picks
`origin/HEAD` first in Ops. Confirm plan lint used the expected base
and saw every changed plan still in the checkout. Record the files sent
to Markdown lint. Fall back to full if the comparison cannot be set up.
Doc deletions still run Docs, plan lint, and Sprawl.

## Gate evidence and merge admission

### The integrator runs the scoped checks and lands the commit it tested

Admission evidence comes only from a run the merging host makes itself.
A worker's own run and brief help the worker, but they never admit a merge.
This holds for local and offloaded workers alike, so no receipt crosses
hosts.

The integrator builds the prospective merge commit in a detached scratch
checkout. It resolves the recipe from the pinned inputs, runs it after
`wait-for-cpu` when available, and records the result. Inside the repo lock
it then checks that the target has not moved and fast-forwards the target
to that exact merge commit. If the target moved, it rebuilds the merge and
reruns the recipe. The tree that lands is always the tree that passed.

Use one command, `agent-ops verify`, to display and run the recipe for a
candidate. Its parser and handler live in `verification_cli.py`. Save the
result in Ops-owned state, keyed by run, candidate commit and merge commit,
using the existing ledger record format. Render the info brief from that
result.

Use the brief as human-readable evidence. Match its title and summary to the
canonical rendering. Keep the existing brief fields.

```text
Title: gate: pass tiered verification example
Summary:
Tier: localized
Base: <full base commit>
Target: <full target commit>
Candidate: <full candidate commit>
Merge: <full merge commit that was tested>
Recipe: <policy version and recipe digest>
Commands: just lint typecheck agent-practice-sprawl
          just test plugin/tests/test_example.py
Result: <runner result ID>
```

The runner records arguments, working directory, required environment,
selectors, exit codes, and log location. Hash canonical UTF-8 JSON for the
policy version and resolved recipe. Sort object keys, retain each argument
array's order, and omit insignificant whitespace. Include the target policy
and mapping hashes, required environment, and sorted selector paths. Treat
an unfamiliar schema version as invalid evidence. The integrator never
executes commands copied from a brief.

Keep hold selection in `gate_readiness`. Update report lookup in
`dispatch_worktree_store.py` for the structured result. Call the
verification check after resolving the target and candidate in
`dispatch_worktree_merge.py`. Reuse that check at the unit integrator's
pinned-commit merge boundary in `agent_ops.landing`.

Bind the unit evidence to both run and unit IDs. Keep approved unit checks
and any explicitly required repo checks. On newly approved tiered plans,
choose scoped unit checks during planning. Skip a repeated default check
only where the approved policy allows and the receipt covers it. Never
reinterpret an existing approved full command.

Preserve scope checks, dependency and consult checks, division pauses,
and explicit merge holds. An open decision or blocker brief still holds a
merge. File `gate: fail ...` as a blocker on a failed check. Wrong-tier,
stale, ambiguous or incomplete evidence leaves the branch pending with a
reason. Nonparticipating repositories keep the current gate. Before enabling
an enrolled repo, drain existing workers or obtain new receipts for their
exact tips.

## Full verification after a batch lands

Group ready merges by repository and target in one integration pass. Start
with Agent Practice Ops master and cap a batch at four merges. Use the
existing ledger format to record the pre-batch commit, member dispatch or
unit IDs, individual merge commits, and final commit. Keep this state across
service restarts. Save the batch's prior tip and planned member before
each Git merge. Recover a merge that landed before its ledger update by
checking the recorded parents. Keep member refs until the batch resolves.

Run `just ci` once on the final commit in a detached scratch checkout after
`wait-for-cpu` when available. This runs full pytest, `test-install`,
`test-legion-workspace`, lint, typecheck, Docs, and Sprawl. Keep any additional
required release host smokes and record the tested commit on each host.
Reuse a completed result for the identical commit and gate profile. Give
each in-flight run one owner. Recover interrupted runs without treating
an incomplete result as green. Block further automated merges to that target
until the batch resolves.

### A batch member is not landed until its batch is green

Record each member as `merged-unverified` when its merge commit reaches
master. Record it as landed only after the batch's full gate passes. Run
completion, handoffs, briefs and release readiness treat
`merged-unverified` as not landed. On a red batch each member becomes
`reverted`.

The integrator refuses a candidate whose tip is already an ancestor of the
target. Without this, a reverted member's branch would merge as an empty
no-op and could be reported as landed. Re-landing a reverted member needs
a new dispatch based on the revert tip that reapplies the change, and that
dispatch is always `full` tier.

### Recovery from a red batch

On red, hold releases and new merges. Automatically revert the batch's merge
commits in reverse order using their first parents when policy permits it,
the target still equals the failed tip, and the checkout is clean. Verify
the complete revert restores the pre-batch tree in scratch. Under the
repo lock, fast-forward the clean master checkout to the revert tip only
if master still equals the failed tip.
Preserve the failed commits, logs, and membership. Mark each affected work
item reverted. Verify the new revert commit with the full gate before it ships.

If a safe revert is unavailable, file one blocker and queue one fix-up dispatch
with the failing logs and batch IDs. Permit that recovery merge through the
batch-red stop with ordinary holds and authorization still applied. Run the
full gate on the result. Persist the failure and recovery state across ticks,
including a failed or interrupted recovery.

### Exact-commit install and release

Resolve the requested install or release revision once. Require it to match
a green full result for the required profile and host evidence. A green
ancestor or branch brief cannot satisfy this check. Keep tag grants,
isolated installer checks, and deployment from copied artifacts. Allow
the full gate's installer smoke to exercise its candidate in scratch before
a full result exists. Enforce the full result on the live install path
before writes. A merge or checkout must never hot-reload running code.

## Units

`unassigned` in the modules column stands for `agent_ops.verification`
until the lead approves its charter. Plan lint accepts only modules that
`agent-practice-sprawl.toml` declares. Every unit stays held until the
execution copy names the module.

Each check runs, by path, every test file that imports a module the unit
changes, as plan-lint finds them at `a7234ca`. Re-run plan-lint before
dispatching a unit and add any newly reported files.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| t1 | Classify a diff, resolve scoped recipes and add agent-ops verify | unassigned, agent_ops.cli | | yes | `just test plugin/tests/test_verification.py plugin/tests/test_cli.py plugin/tests/_claims_helpers.py plugin/tests/_decision_helpers.py plugin/tests/recipe_runner/test_recipe_exec.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_chat.py plugin/tests/test_claims.py plugin/tests/test_cleanup.py plugin/tests/test_codex_config.py plugin/tests/test_decision_dashboard.py plugin/tests/test_decision_queue.py plugin/tests/test_desks.py plugin/tests/test_dispatch.py plugin/tests/test_dispatch_queue.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_divisions.py plugin/tests/test_executor_recovery.py plugin/tests/test_fleet.py plugin/tests/test_garden.py plugin/tests/test_garden_determinism.py plugin/tests/test_handoffs.py plugin/tests/test_host_clean.py plugin/tests/test_host_pin.py plugin/tests/test_inbox_cutover.py plugin/tests/test_integrate.py plugin/tests/test_layout_auto.py plugin/tests/test_leader_guard.py plugin/tests/test_merge_holds.py plugin/tests/test_message.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_mode_gate.py plugin/tests/test_offload.py plugin/tests/test_offload_default.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_schedule.py plugin/tests/test_offload_sync.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pipeline.py plugin/tests/test_plugin_scope.py plugin/tests/test_prebrief_audit.py plugin/tests/test_preempt.py plugin/tests/test_quota_select.py plugin/tests/test_ready_work.py plugin/tests/test_ready_work_independent.py plugin/tests/test_reconcile.py plugin/tests/test_relabel.py plugin/tests/test_rotation_guard.py plugin/tests/test_skeleton_stall.py plugin/tests/test_spawn.py plugin/tests/test_sprawl_grant.py plugin/tests/test_standing_desk.py plugin/tests/test_stop_defer.py plugin/tests/test_summary.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py plugin/tests/test_transcript_archive.py plugin/tests/test_units.py plugin/tests/test_usage_breakdowns.py` |
| t2 | Run and verify evidence on both merge paths | unassigned, agent_ops.dispatch_worktree, agent_ops.landing, tests.dispatch_worktree, tests.integrate | t1 | no | `just test plugin/tests/test_verification.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_integrate.py plugin/tests/_clean_helpers.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_dispatch_release.py plugin/tests/test_dispatch_worker.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_folder_trust.py plugin/tests/test_guards.py plugin/tests/test_merge_holds.py plugin/tests/test_message_pointer.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pipeline.py plugin/tests/test_preempt.py plugin/tests/test_ready_work_independent.py plugin/tests/test_skeleton_stall.py plugin/tests/test_stop_defer.py plugin/tests/test_token_usage.py` |
| t3 | Verify batches and recover on red | unassigned, agent_ops.dispatch_worktree, agent_ops.landing, agent_ops.workers, tests.dispatch_worktree, tests.integrate, tests.dispatch | t2 | no | `just test plugin/tests/test_verification.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_integrate.py plugin/tests/test_dispatch.py plugin/tests/_clean_helpers.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_codex_config.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_dispatch_release.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_folder_trust.py plugin/tests/test_guards.py plugin/tests/test_inbox_cutover.py plugin/tests/test_merge_holds.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pane_tmp.py plugin/tests/test_pipeline.py plugin/tests/test_preempt.py plugin/tests/test_quota_select.py plugin/tests/test_ready_work_independent.py plugin/tests/test_reconcile.py plugin/tests/test_skeleton_stall.py plugin/tests/test_spawn.py plugin/tests/test_stop_defer.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py` |
| t4 | Require the full result at install and release | agent_ops.release, tests.dispatch-release | t3 | no | `just test-install test plugin/tests/test_release_guard.py plugin/tests/test_dispatch_release.py plugin/tests/test_config.py plugin/tests/test_projects_root.py` |
| t5 | Render verification guidance in worker prompts | agent_ops.dispatch_worktree, agent_ops.workers, tests.dispatch_worktree, tests.oversee-dispatch | t2, t3, t4 | no | `just test plugin/tests/test_dispatch_worktree.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_dispatch_worker.py plugin/tests/_clean_helpers.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_codex_config.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_dispatch_release.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_folder_trust.py plugin/tests/test_guards.py plugin/tests/test_inbox_cutover.py plugin/tests/test_integrate.py plugin/tests/test_merge_holds.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_pane_tmp.py plugin/tests/test_pipeline.py plugin/tests/test_preempt.py plugin/tests/test_quota_select.py plugin/tests/test_reconcile.py plugin/tests/test_skeleton_stall.py plugin/tests/test_spawn.py plugin/tests/test_stop_defer.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py` |

### Implementation and acceptance by unit

1. **t1.** Add the approved charter entry to `agent-practice-sprawl.toml`.
   Write `plugin/scripts/agent_ops/verification.py` for classification and
   recipe resolution, and `plugin/scripts/agent_ops/verification_cli.py`
   for the `agent-ops verify` parser and handler. Register them from
   `cli.py` in two lines plus the import. Put all classifier fixtures in
   `plugin/tests/test_verification.py`, not in
   `plugin/tests/test_dispatch_worktree.py`. Replay plans, code with and
   without docs, test-only changes, unmapped or cross-module changes,
   imported-name edits, thresholds, renames, modes, and config edits. Prove
   eligible recipes skip full pytest and both smoke steps.
2. **t2.** Run the recipe on the prospective merge commit in scratch and
   land that exact commit. Exercise standalone, offloaded, and plan-unit
   merges. Reject altered commands, wrong tiers, missing tests, a worker
   receipt offered as admission evidence, changed tips, and target drift.
   Replay open holds on both paths. Keep scoped admission disabled until
   t3–t5 are ready.
3. **t3.** Reuse existing ticks and Git operations. Batch only standalone
   dispatch landings and registered completed-run landings on master. Check
   the aggregate diff for the completed run. Use the same repo-level batch
   lock for either landing. Keep the run integrator's separate worktree lock.
   Coordinate external landing paths that can move master. Record
   `merged-unverified` and promote members to landed only on a green batch.
   Verify two eligible merges trigger one completed full run. Inject a red
   gate, a crash between merges, a revert conflict, out-of-band ref
   advancement, and an attempt to re-merge a reverted member. Keep batch
   state in `plugin/scripts/agent_ops/verification_batch.py`.
4. **t4.** Check release preflight and the live path in
   `scripts/install.bash`. Test a green exact commit, a green ancestor,
   a moved tag, a failed gate, a `merged-unverified` tip, and missing host
   evidence. Test install in isolation before any authorized live
   deployment. Run both release test files and the installer smoke as the
   unit check specifies.
5. **t5.** Update `dispatch_worktree.build_note` and the unit prompt in
   `spawn.py`. `dispatch_context.py` already calls `build_note` and
   `worktree_env`, so it needs no edit and `agent_ops.dispatch` does not
   grow. Check the standalone launch path through `dispatch_worker.py`.
   Update orchestration templates that prescribe the full branch gate.
   Render the required commands, receipt format, CPU wait guidance, and
   holds. Leave the offloaded return text in `offload_return.py` on
   `just ci` for the pilot, because the integrator reruns the scoped checks
   locally. Replay new and old flows in disposable worktrees before
   enabling the pilot.

### Named-file scope beyond the Sprawl modules

- t1: `justfile`, `agent-practice-sprawl.toml`, `agent-ops-verification.toml`
  and `.markdownlint-cli2.yaml`. Use the approved protected-config write
  list for them when preparing the execution copy.
- t4: `scripts/install.bash` and `tests/install-smoke.bash`.
- t5: any edited orchestration skill files under `plugin/skills/`.

Use the existing named-file scope path and get the bindings reviewed. Keep
new event types internal to Ops.

### Builds handoff after the Ops prompt update

Dispatch this unit separately in Agent Practice Builds after t5. Update
**Hand off repository verification** in
`plugin/skills/agent-practice-builds/SKILL.md` and the worked handoff in
`plugin/skills/agent-practice-builds/references/recipes.md`. Explain how
workers find and run the repository recipe, file results, and distinguish
branch checks from the full gate. Keep the full gate where no tier policy
is enabled. Run `just ci` in Builds and check the guidance
against the Ops pilot. It has no planned code growth in its measured
`plugin` module, which is at 100 of 100.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | `agent_ops.verification` owns classification, recipes, evidence and batch state, so the modules at their caps grow only by their call sites. |
| New external services or daemons | 0 | 0 | 0 | Reuse existing ticks and build queue. |
| New protocols or wire formats | 0 | 0 | 0 | Reuse brief fields and the existing ledger event format. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Reuse Git, pytest, just and current state storage. |
| New lines | 1,400 | 1,320 | 0 | About 1,170 Sprawl-counted lines plus 150 config, Bash and skill lines, including tests. The per-unit breakdown follows. |

### Planned lines per unit

| Unit | Planned | Where the lines go |
| --- | ---: | --- |
| t1 | about 400 | 190 source and 155 test in `agent_ops.verification`, 17 in `agent_ops.cli`, about 40 in `justfile`, the two TOML files and the Markdown lint config |
| t2 | about 220 | 60 in `agent_ops.verification`, 30 in `agent_ops.dispatch_worktree`, 15 in `agent_ops.landing`, 70 in `tests.dispatch_worktree`, 45 in `tests.integrate` |
| t3 | about 420 | 150 source and 90 test in `agent_ops.verification`, 20 in `agent_ops.landing`, 10 in `agent_ops.dispatch_worktree`, 12 in `agent_ops.workers`, 50 in `tests.integrate`, 60 in `tests.dispatch_worktree`, 28 in `tests.dispatch` |
| t4 | about 170 | 55 in `agent_ops.release`, 45 in `tests.dispatch-release`, about 70 in `scripts/install.bash` and `tests/install-smoke.bash` |
| t5 | about 110 | 10 in `agent_ops.dispatch_worktree`, 8 in `agent_ops.workers`, 20 in `tests.dispatch_worktree`, 30 in `tests.oversee-dispatch`, about 42 in skill files |
| Total | about 1,320 | |

t3 is the largest unit because batch state, automatic revert and the
fix-up path all land there. The 80-line gap between planned and budget
covers estimate error in t3.

### Sprawl measurements at a7234ca

`agent-practice-sprawl plan-lint` counted nonblank lines for Ops at master
`a7234ca`, attached tests included, as `check` counts them. Builds was
measured at `44cb9fa`. Caps come from the repositories'
`agent-practice-sprawl.toml` files. Re-measure before writing each unit.

| Sprawl module | Current | Cap | Headroom |
| --- | ---: | ---: | ---: |
| `agent_ops.dispatch_worktree` | 1028 | 980 | -48 |
| `tests.dispatch_worktree` | 816 | 768 | -48 |
| `agent_ops.cli` | 1661 | 1637 | -24 |
| `agent_ops.landing` | 1023 | 1023 | 0 |
| `tests.integrate` | 1161 | 1161 | 0 |
| `agent_ops.workers` | 1322 | 1277 | -45 |
| `tests.dispatch` | 1639 | 1560 | -79 |
| `agent_ops.release` | 695 | 695 | 0 |
| `tests.dispatch-release` | 148 | 152 | 4 |
| `agent_ops.dispatch` | 1004 | 976 | -28 |
| `tests.oversee-dispatch` | 427 | 378 | -49 |
| Builds `plugin` | 100 | 100 | 0 |

### Budget raises and import edges by unit

Each line is a scope line for the lead's grant. All rows use plan-lint's counts
at `a7234ca`. The four capped `tests.*` rows are approved planning ceilings,
as in [Module budgets](#module-budgets); the rest are still requests. A module shared by several
units gets one raise that covers them all.

| Module | Current / cap | Units and planned growth | Scope line |
| --- | --- | --- | --- |
| `agent_ops.cli` | 1661 / 1637 | t1: 17 | `agent_ops.cli` budget_lines 1637 -> 1678 |
| `agent_ops.dispatch_worktree` | 1028 / 980 | t2: 30, t3: 10, t5: 10 | `agent_ops.dispatch_worktree` budget_lines 980 -> 1078 |
| `tests.dispatch_worktree` | 816 / 768 | t2: 70, t3: 60, t5: 20 | `tests.dispatch_worktree` budget_lines 768 -> 966 |
| `agent_ops.landing` | 1023 / 1023 | t2: 15, t3: 20 | `agent_ops.landing` budget_lines 1023 -> 1058 |
| `tests.integrate` | 1161 / 1161 | t2: 45, t3: 50 | `tests.integrate` budget_lines 1161 -> 1256 |
| `agent_ops.workers` | 1322 / 1277 | t3: 12, t5: 8 | `agent_ops.workers` budget_lines 1277 -> 1342 |
| `agent_ops.release` | 695 / 695 | t4: 55 | `agent_ops.release` budget_lines 695 -> 750 |
| `tests.dispatch-release` | 148 / 152 | t4: 45 | `tests.dispatch-release` budget_lines 152 -> 197 |
| `tests.dispatch` | 1639 / 1560 | t3: 28 | `tests.dispatch` budget_lines 1560 -> 1667 |
| `tests.oversee-dispatch` | 427 / 378 | t5: 30 | `tests.oversee-dispatch` budget_lines 378 -> 457 |
| `agent_ops.dispatch` | 1004 / 976 | none | no raise; no growth |

New import edges, each requested with its exact scope and expiry:

- `agent_ops.cli -> agent_ops.verification`, t1, for `verification_cli.py`.
- `agent_ops.dispatch_worktree -> agent_ops.verification`, t2.
- `agent_ops.landing -> agent_ops.verification`, t2.
- `agent_ops.release -> agent_ops.verification`, t4.

The new module's own imports are `agent_ops.verification -> agent_ops.tools`,
`agent_ops.verification -> agent_ops.divisions` and
`agent_ops.verification -> agent_ops.module_scope`. Add
`agent_ops.verification` to the `consumers` lists of those three modules
in the same t1 change.

### The proposed agent_ops.verification charter

```toml
[[module]]
name = "agent_ops.verification"
paths = [
  "plugin/scripts/agent_ops/verification.py",
  "plugin/scripts/agent_ops/verification_batch.py",
  "plugin/scripts/agent_ops/verification_cli.py",
]
tests = ["plugin/tests/test_verification.py"]
budget_lines = 740
reason = "New for tiered verification (docs/plans/2026-12-14-tiered-verification.md); about 645 planned source and test lines plus 15%."
owns = "Classifying a dispatch or unit diff into a verification tier, resolving and running the scoped recipe, recording check evidence, and tracking post-merge batches through their full gate and recovery."
capabilities = ["subprocess"]
may_import = ["agent_ops.tools", "agent_ops.divisions", "agent_ops.module_scope"]
consumers = ["agent_ops.cli", "agent_ops.dispatch_worktree", "agent_ops.landing", "agent_ops.release"]
```

The 740-line cap is a ceiling. t1 sets the measured cap after its scratch
replay and never above 740. Putting this code in an existing module does
not work. Each existing module that could hold it is at its cap or within 14 lines of it, and
`agent_ops.release` may not import `agent_ops.dispatch_worktree` or
`agent_ops.landing` without new edges that cross charters.

## Module budgets

`agent-practice-sprawl plan-lint` measured these four test modules at
master `a7234ca`, counting attached tests as `check` does. Each is already
at or over its `budget_lines`. Lead decision `b-20261219-0342-7977`
approved these planning ceilings after expert review `b-20261219-0341-b75a`,
on request `b-20261219-0340-7dff`. They do not change the live charter.
Remeasure and take a scoped charter grant when each unit is ready.

| module | cap | estimates | grant |
| --- | --: | --- | --- |
| tests.dispatch | 1667 | t3: 28 | b-20261219-0342-7977 |
| tests.dispatch_worktree | 966 | t2: 70, t3: 60, t5: 20 | b-20261219-0342-7977 |
| tests.integrate | 1256 | t2: 45, t3: 50 | b-20261219-0342-7977 |
| tests.oversee-dispatch | 457 | t5: 30 | b-20261219-0342-7977 |

## Grants and decisions

- The lead decides the new module with independent expert review, under
  `b-20261215-0019-6c56`: its charter, 740-line ceiling, three imports and
  four consumers above. No unit runs before that decision.
- The lead grants the ten raises and four consumer edges above, with
  independent expert evidence. Resolve any `redesign` finding from the new
  charter or obtain a scoped grant before enforcement.
  `agent_ops.dispatch_worktree` already carries a redesign due by
  2027-01-13 under lead decision b-20261214-0045-e36d.
- Use the Ops authority and Sprawl grant flow with independent expert
  evidence where the owner's remit applies. This plan grants no exception
  or baseline increase. Verify the existing Markdown toolchain before
  proposing any dependency.
- The pilot proposes one production module, five paths, 100 changed lines,
  four merges per batch, and automatic revert where safe. If the pilot
  misclassifies work or misses receipts, disable scoped admission and restore
  the full branch gate. Keep red-batch holds until recovery is verified.

## Estimated savings from recent dispatches

Omarchy-main install evidence for `d-20261214-0745-aee8`,
`d-20261214-0845-346d`, and `d-20261214-0942-47ce` contains five full
pytest runs. They took 167.10–204.00 elapsed seconds for 2,041–2,069
tests, with a median of 187.32 seconds. These results appear in
`main-ci.log` and, where present, `main-ci-verified-grants.log` under each
dispatch's install evidence folder. The logs show the smoke steps but
provide no CPU totals or individual smoke times. The division brief for
`d-20261214-0940-76ea` records a plan-only branch running 2,069 tests.

For four eligible branches plus one post-merge gate, full pytest runs fall
from five to one, an 80% reduction. The four skipped suites represent
11.1–13.6 minutes of gross pytest wall time, plus four branch runs of each
smoke recipe. Subtract targeted pytest, the integrator's scoped rerun on
the merging host, and any added lint cost to estimate net savings. In the
pilot, capture elapsed, user, and system time per gate and smoke on the
same host. Report net CPU savings and time to the first green batch before
expanding the rollout.

## Library search

Not needed: Git provides diff and commit identity, and the standard
library's `ast` reads imported names. Existing just recipes, pytest,
Agent Practice Docs and Sprawl supply the checks.
