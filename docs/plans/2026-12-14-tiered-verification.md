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
- **Status:** draft
- **Read when:** changing dispatch verification, merge admission, or the Builds
  verification handoff.
- **Search terms:** tiered verification, scoped CI, gate brief, batch CI,
  exact commit, owner directive h-20261214-1018-d8b8.

## Goal

The current build prompt requires `just ci` for every dispatch worktree.
The merge check looks for a phrase in a brief. It does not check the diff or
commands. Owner directive `h-20261214-1018-d8b8` asks to keep full coverage
while removing repeated full-suite runs for routine changes.

## Architecture

Standalone build dispatches merge through `cmd_tick_dispatches` and
`dispatch_worktree.integrate_completed`. The brief selector,
`gate_readiness`, lives in `dispatch_worktree_target.py`. The report store
is `dispatch_worktree_store.py`. For plan units, `dispatch._integrate_done`
calls `integrate.integrate` and lands units on `run/<id>/integration`.
Both merge paths need the same verification policy. Keep unit integration
off master. Submit the completed run tip through the existing authorized
landing path as one batch member and verify its aggregate diff. For the
pilot, wrap that tip in a normal build dispatch if the run has no other
registered landing path. Direct
unit integration keeps the approved run checks and does not count as
landing a batch on master.

## Tech Stack

Reuse Python, Git, just, pytest, Agent Practice Docs, Agent Practice Sprawl,
Markdown lint, and the existing build queue and Ops ledgers.

## Global Constraints

Keep explicit holds, run and unit authorization, and exact-commit release
grants. Preserve isolated install checks and the no-hot-reload rule.
Enable scoped gates only on repositories that opt in.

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
| `localized` | At most one production Sprawl module and its explicitly associated tests. Up to five paths and 100 added plus deleted lines, including any eligible docs. | `just lint typecheck agent-practice-sprawl`, then `just test <resolved pytest paths...>`. Run `just docs-scoped` if the diff includes eligible docs. |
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

Expand the mapped selectors to sorted, unique pytest paths. Include the
mapped tests for contracts that the module depends on. Require at least
one collected test and a successful run. Shared fixtures, public contract
changes, tooling, policies, hooks, CI, dependency, installer, and release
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

Use one command to display and run the recipe for a candidate. Save the
result in Ops-owned state, keyed by run and candidate commit, using the
existing ledger record format. Render the info brief from that result.

Use the brief as human-readable evidence. Match its title and summary to the
canonical rendering. Keep the existing brief fields.

```text
Title: gate: pass tiered verification example
Summary:
Tier: localized
Base: <full base commit>
Target: <full target commit>
Candidate: <full candidate commit>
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
an unfamiliar schema version as invalid evidence.

The runner writes a pass after every required command succeeds. The
integrator resolves the recipe independently from the pinned inputs. It
compares the claimed tier, exact commands, and identity with the runner
result. It never executes commands copied from a brief. Check the worktree,
then recheck the candidate and target inside the repo lock immediately
before the merge.

Keep hold selection in `gate_readiness`. Update report lookup in
`dispatch_worktree_store.py` for the structured result. Validate evidence
after resolving the target and candidate in `dispatch_worktree_merge.py`.
Reuse that check at the unit integrator's pinned-commit merge boundary.

Bind the unit evidence to both run and unit IDs. Keep approved unit checks
and any explicitly required repo checks. On newly approved tiered plans,
choose scoped unit checks during planning. Skip a repeated default check
only where the approved policy allows and the receipt covers it. Never
reinterpret an existing approved full command.

Validate offloaded build returns locally. A missing local receipt triggers
verification or a hold.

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

Resolve the requested install or release revision once. Require it to match
a green full result for the required profile and host evidence. A green
ancestor or branch brief cannot satisfy this check. Keep tag grants,
isolated installer checks, and deployment from copied artifacts. Allow
the full gate's installer smoke to exercise its candidate in scratch before
a full result exists. Enforce the full result on the live install path
before writes. A merge or checkout must never hot-reload running code.

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| t1 | Classify a diff and resolve scoped recipes | agent_ops.dispatch_worktree, tests.dispatch_worktree | | yes | `just test plugin/tests/test_dispatch_worktree.py` |
| t2 | Verify evidence on both merge paths | agent_ops.dispatch_worktree, agent_ops.landing, agent_ops.cli, tests.dispatch_worktree, tests.integrate | t1 | no | `just test plugin/tests/test_dispatch_worktree.py plugin/tests/test_integrate.py` |
| t3 | Verify batches and recover on red | agent_ops.dispatch_worktree, agent_ops.landing, agent_ops.workers, tests.dispatch_worktree, tests.integrate, tests.dispatch | t2 | no | `just test plugin/tests/test_dispatch_worktree.py plugin/tests/test_integrate.py plugin/tests/test_dispatch.py` |
| t4 | Require the full result at install and release | agent_ops.release, tests.dispatch-release | t3 | no | `just test-install test plugin/tests/test_release_guard.py plugin/tests/test_dispatch_release.py` |
| t5 | Render verification guidance in worker prompts | agent_ops.dispatch_worktree, agent_ops.dispatch, agent_ops.workers, tests.dispatch, tests.oversee-dispatch | t2, t3, t4 | no | `just test plugin/tests/test_dispatch_worker.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_dispatch.py` |

### Implementation and acceptance by unit

1. **t1.** Charter `agent_ops.verification` to own classification,
   recipe resolution, check evidence, and batch state. Start at
   `plugin/scripts/agent_ops/verification.py`. Keep classifier fixtures in
   `plugin/tests/test_dispatch_worktree.py`. Set the measured charter cap
   after the scratch replay. Replay plans, code with and without docs, test-only
   changes, unmapped or cross-module changes, thresholds, renames, modes,
   and config edits. Prove eligible recipes skip full pytest and both smoke steps.
2. **t2.** Exercise standalone, offloaded, and plan-unit merges. Reject
   altered commands, wrong tiers, missing tests, stale receipts, changed tips,
   and target drift. Replay open holds on both paths. Keep scoped admission
   disabled until t3–t5 are ready.
3. **t3.** Reuse existing ticks and Git operations. Batch only standalone
   dispatch landings and registered completed-run landings on master. Check
   the aggregate diff for the completed run. Use the same repo-level batch
   lock for either landing. Keep the run integrator's separate worktree lock.
   Coordinate external landing paths that can move master. Verify two eligible
   merges trigger one completed full run. Inject a red gate, a crash
   between merges, a revert conflict, and out-of-band ref advancement.
4. **t4.** Check release preflight and the live path in
   `scripts/install.bash`. Test a green exact commit, a green ancestor,
   a moved tag, a failed gate, and missing host evidence. Test install in
   isolation before any authorized live deployment. Run both release test
   files and the installer smoke as the unit check specifies.
5. **t5.** Update `dispatch_worktree.build_note`, `dispatch_context.py`,
   and the unit prompt in `spawn.py`. Check the standalone launch path
   through `dispatch_worker.py`. Update orchestration
   templates that prescribe the full branch gate. Render the required commands,
   receipt format, CPU wait guidance, and holds. Replay new and old flows in
   disposable worktrees before enabling the pilot.

### Builds handoff after the Ops prompt update

Dispatch this unit separately in Agent Practice Builds after t5. Update
**Hand off repository verification** in
`plugin/skills/agent-practice-builds/SKILL.md` and the worked handoff in
`plugin/skills/agent-practice-builds/references/recipes.md`. Explain how
workers find and run the repository recipe, file results, and distinguish
branch checks from the full gate. Keep the full gate where no tier policy
is enabled. Run `just ci` in Builds and check the guidance
against the Ops pilot.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | Shared classifier, recipe resolution, and batch state. |
| New external services or daemons | 0 | 0 | 0 | Reuse existing ticks and build queue. |
| New protocols or wire formats | 0 | 0 | 0 | Reuse brief fields and the existing ledger event format. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Reuse Git, pytest, just and current state storage. |
| New lines | 650 | 650 | 0 | Working ceiling across both repos, including tests. |

### Sprawl measurements and available headroom

`agent-practice-sprawl measure --json` counted nonblank lines for Ops at
`401cdd8` and Builds at `44cb9fa`. Caps come from the repositories'
`agent-practice-sprawl.toml` files. Re-measure before writing each unit.

| Unit | Sprawl module | Current | Cap | Headroom |
| --- | --- | ---: | ---: | ---: |
| t1–t3, t5 | `agent_ops.dispatch_worktree` | 746 | 760 | 14 |
| t1–t3 | `tests.dispatch_worktree` | 576 | 577 | 1 |
| t2 | `agent_ops.cli` | 1593 | 1593 | 0 |
| t2–t3 | `agent_ops.landing` | 1000 | 1000 | 0 |
| t2–t3 | `tests.integrate` | 1155 | 1155 | 0 |
| t3, t5 | `agent_ops.workers` | 1271 | 1271 | 0 |
| t3, t5 | `tests.dispatch` | 1531 | 1560 | 29 |
| t4 | `agent_ops.release` | 695 | 695 | 0 |
| t4 | `tests.dispatch-release` | 148 | 152 | 4 |
| t5 | `agent_ops.dispatch` | 663 | 664 | 1 |
| t5 | `tests.oversee-dispatch` | 328 | 378 | 50 |
| Builds handoff | Builds `plugin` | 100 | 100 | 0 |

The Units table names established Ops scopes. Before approval, bind t1
to the new verification path and its tests. Include `justfile`,
`agent-practice-sprawl.toml`, `agent-ops-verification.toml`, and
`.markdownlint-cli2.yaml` in its named-file scope. When preparing the
execution copy, use the approved protected-config write list for those
files. Bind t4 explicitly to `scripts/install.bash` and
`tests/install-smoke.bash` alongside its release code and test files.
Bind t5 explicitly to any edited orchestration skill files. Use the
existing named-file scope path and get the bindings reviewed. Keep new
event types internal to Ops. The Builds handoff has no planned code growth
in its measured plugin module.

## Grants and decisions

- Request a `new-module` grant and charter for shared verification.
  Measure connector and test changes before requesting any `budget_lines`
  limit-weakening. The zero-headroom rows require a grant for net additions.
- Resolve any `redesign` finding from the new charter or obtain a scoped
  grant before enforcement. Review import edges from
  `agent_ops.dispatch_worktree`, `agent_ops.landing`, and `agent_ops.release`
  to the new module. Request only measured edges that the implementation
  needs, with their exact scope and expiry.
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
smoke recipe. Subtract targeted pytest and any added lint cost to estimate net
savings. In the pilot, capture elapsed, user, and system time per gate and
smoke on the same host. Report net CPU savings and time to the first green
batch before expanding the rollout.

## Library search

Not needed: Git provides diff and commit identity. Existing just recipes,
pytest, Agent Practice Docs and Sprawl supply the checks.
