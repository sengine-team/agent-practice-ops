---
kind: plan
status: partial
created: 2026-12-20
last_verified: 2026-12-22
---

# Prove whole plans shipped, and gate merge, install and live state on that proof

<!--markdownlint-configure-file {"MD013":{"tables":false,"code_blocks":false}}-->

Agent Ops should prove that a plan is implemented, not trust a worker's report
or a checkbox. Each plan unit gets an executable acceptance contract. A separate
ledger links commits to units. `agent-ops plan verify` runs every contract
against one commit or the live install and writes a receipt. Three gates read
those receipts: pre-merge, pre-install and post-install. Only the tool marks a
plan `implemented`, and garden re-checks implemented plans nightly. All of it
lives in one new module, `agent_ops.verification`. The module also takes the
tiered-verification work from an earlier plan and
that plan's three open gaps. This plan is the design. Each implementation unit
below is its own build dispatch.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** changing plan acceptance contracts, `agent-ops plan verify`,
  verification receipts, the commit-to-unit ledger, pre-merge, pre-install or
  post-install gates, land-and-push protection, or nightly re-verification of
  implemented plans.
- **Search terms:** plan verification, whole-plan proof, acceptance contract,
  unit contract, plan verify, verification receipt, shipped partial missing
  regressed, commit unit ledger, patch-id, pre-install gate, post-install
  rollback, candidate on origin, merged but unpushed, auto-push after merge,
  post-merge Sprawl, markdownlint parity, agent_ops.verification charter.

## The owner requests this plan answers

The owner filed four handoffs on 2026-12-20. This plan designs them as one
module.

| Handoff | Request | Where it lands |
| --- | --- | --- |
| `h-20261220-0844-f49a` | Make the shipped-versus-plan audit an acceptance gate before merge, before install and after install. The candidate must be on origin. Fix the audit worker's scratch HOME, which the hook blocked. | [Three gates read the receipts](#three-gates-read-the-receipts), [Checks run in a scratch HOME the tool creates](#checks-run-in-a-scratch-home-the-tool-creates) |
| `h-20261220-0845-e994` | Prove a whole plan: every unit has executable checks, `plan verify --sha` or `--live`, receipts, the tool sets Done, and garden re-verifies nightly. | [Every unit carries an acceptance contract](#every-unit-carries-an-acceptance-contract) through [Garden re-verifies implemented plans nightly](#garden-re-verifies-implemented-plans-nightly) |
| `h-20261220-0847-3e40` | Keep commit-to-unit links in a separate Agent Ops ledger, not in commit messages. Survive rebases through dispatch ID and patch-id. | [Commit-to-unit links live in an Agent Ops ledger](#commit-to-unit-links-live-in-an-agent-ops-ledger) |
| `h-20261220-0851-182a` | Fold in gaps G1 land and push protection, including auto-push after merge, G2 post-merge Sprawl, and G3 markdownlint parity from the tiered-verification plan. | [The three tiered-verification gaps](#the-three-tiered-verification-gaps) |

`h-20261220-0847-3e40` replaces item 2 of `h-20261220-0845-e994`. No
`Plan-Unit:` commit trailer is used anywhere in this design.

## Why a report of done is not enough

Three failures on 2026-12-20 show the gap.

- **A partial plan was installed.** Live Agent Ops `8b8fc68` was installed while
  plan `2026-12-20-garden-consolidation-and-filing-dedupe` had units 2, 4 and 5
  unbuilt. Audit brief `b-20261220-0843-ccda` found it after the fact. Nothing
  compared the plan with the candidate before the install.
- **Merged work sat unpushed.** Master held commits that were not on origin. The
  integrator lands on the local master checkout and never pushes. The install
  path accepts a local commit.
- **The audit could not run its checks.** The audit worker's hook refused
  `mktemp`, so the audit used `--help` output only. It ran no tests and replayed
  no behavior in a scratch HOME.

The pilot below found a fourth failure while this plan was written. Unit 1 of
the consolidation plan promised a fixture under
`plugin/tests/fixtures/consolidate/` and key tests over real titles. Neither
exists, and no test covers unit 6's garden wiring, but the audit called both
units shipped. A written contract would have caught them.

## What exists today

File evidence was read at master `68e895e`.

- **Run plans have a `check` column.** A plan's `## Units` table names one
  command per unit. `agent_ops.units` stores it, and `integrate` runs it when a
  run unit lands on `run/<id>/integration`. Nothing re-runs it later, and
  nothing runs it for a plan built by standalone dispatches, as the
  consolidation plan was.
- **Build-scope checks are designed, not built.**
  `docs/plans/2026-12-19-plan-vs-diff-integration.md` units s1 to s5 compare a
  dispatch's diff with its `--scope`. They check paths, not plan units.
- **Tiered verification is designed, not built.**
  An earlier plan proposes
  `agent_ops.verification` with a 740-line ceiling for diff tiers, scoped
  recipes, batch verification and exact-commit install. Brief
  `b-20261214-1115-f98e` keeps it open. Triage `b-20261220-0851-415c` names its
  three gaps.
- **Integration does not push.** `pipeline_git.fast_forward_land` pushes only
  when `LandOptions.push` is set (`pipeline_git.py:37`, `:204-210`), which
  `pipeline` takes from an opt-in `--push` flag (`pipeline_cli.py:102`). The
  dispatch integrator and `landing` never set it, so their merges stay local.
  `release_guard` checks `--allow-push` grants for releases.
- **Install pins a commit but not a proof.** `release_guard` and `release_auth`
  check tag and push grants for a commit. They do not ask whether the commit
  implements anything.
- **The audit worker could not make a scratch HOME.** Brief
  `b-20261220-0843-ccda` says the worker hook blocked `mktemp`, so it ran no
  behavior replays or tests. The guard treats shell file writes as mutating;
  `plugin/tests/test_hook.py:132-141` shows the same guard refusing a
  `mktemp`-and-`mv` script.

## One module owns contracts, links, runs, receipts and gates

`agent_ops.verification` owns everything that decides whether code is proven.
Callers ask it for a verdict and keep their own merge, landing, install and
garden logic.

| File | Owns |
| --- | --- |
| `verification_contract.py` | Parsing and validating a plan's acceptance contract. Pure. |
| `verification_links.py` | The commit-to-unit ledger: record, correct, and resolve after rebase. |
| `verification_run.py` | Running one check in a scratch checkout and scratch HOME, with a timeout. |
| `verification_receipt.py` | Per-unit verdicts, regression against the previous receipt, the receipt store. |
| `verification_gates.py` | Pre-merge, pre-install and post-install decisions from receipts. |
| `verification_push.py` | Deciding whether a landed target must be pushed, and checking that it is on origin. It never pushes itself. |
| `verification_tier.py` | Diff tier and scoped recipe, from the tiered-verification plan. |
| `verification_batch.py` | Post-merge batch state and red-batch recovery, from the tiered-verification plan. |
| `verification_cli.py` | `agent-ops plan verify`, `plan links`, `plan receipts`, and `verify`. |

Consumers are `agent_ops.cli`, `agent_ops.dispatch_worktree`,
`agent_ops.landing`, `agent_ops.pipeline`, `agent_ops.release` and
`agent_ops.garden`. The module imports `agent_ops.tools`, `agent_ops.divisions`,
`agent_ops.module_scope` and `agent_ops.units`. It reads plan files itself and
asks `units` only for a run's stored unit rows. None of those four imports any
consumer, so the edges form no cycle.

Gates return decisions; they never act. A gate returns `pass`, `would-refuse` or
`refuse` with its reasons and receipt ID. The caller reads its own rule mode
from `config`, files the brief, opens the hold, pushes or rolls back. That keeps
`config`, `briefs`, `wake` and `merge_holds` out of this module's imports, and
keeps rollback in the installer, which already owns it. The charter request is
in [The charter request](#the-charter-request).

The scope test: nothing here adds a database, a daemon, a service or an LLM
call. If an implementer needs one, the work has outgrown this plan.

## Every unit carries an acceptance contract

A plan states its contract in one fenced `toml` block under a heading named `##
Acceptance contract`. Each unit has an ID and at least one check. The ID matches
the plan's units table: its `id` column when there is one, otherwise the leading
integer of the row's first cell, so `1. Keys and fixture` is `1`.

```toml
[[unit]]
id = "4"
title = "Apply, receipts, undo"

[[unit.check]]
kind = "path"
path = "plugin/scripts/agent_ops/consolidate_store.py"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_consolidate_store.py::test_undo_restores_bytes"

[[unit.check]]
kind = "cli"
argv = ["plugin/scripts/agent-ops", "consolidate", "--help"]
expect = "--apply"
```

Five check kinds cover what plans promise.

| Kind | Fields | Passes when |
| --- | --- | --- |
| `path` | `path` | The file exists in the checked-out commit. |
| `pytest` | `node` | The named test node exists and passes. A missing node fails, so renaming a test cannot pass by accident. |
| `cli` | `argv`, `expect`, optional `exit` | The command, run from the checkout's entry point `plugin/scripts/agent-ops`, exits with `exit` (default 0) and its output contains `expect`. |
| `live` | `argv`, `expect` | As `cli`, but only under `--live`, against the installed binary. Under `--sha` it is `not-run`. |
| `manual` | `reviewer` | A brief by the named reviewer role cites the unit and the receipt's commit. Plan review accepts it only when no executable check is possible. |

`argv` is a list, never a shell string. A check may not write outside its
scratch checkout and scratch HOME. Contract parsing is pure. `plan lint` refuses
a plan whose units table has a unit with no contract entry, a contract entry
with no checks, or a duplicate ID. The lint is a new `agent-ops plan lint`
subcommand, separate from Sprawl's `plan-lint`. The whole `agent-ops plan` group
is new: today `cli.py:178` has only `init <plan>`.

Plans written before this design have no contract. `plan verify` reports them as
`no-contract` and never as implemented. A backfill adds the block in a docs-only
dispatch.

## A receipt records a verdict for every unit

A receipt is one JSON object per run of `plan verify`, appended to
`~/.local/state/agent-ops/verification/receipts.jsonl`. It holds:

- the plan path, where the contract was read from, and the SHA-256 of the
  contract block;
- the mode, `sha` or `live`, and the commit checked. Under `--live` this is the
  commit the installed copy reports;
- `on_origin`: whether that commit is reachable from the repo's `origin` default
  branch, after a `git fetch origin`, with the fetched origin SHA recorded
  beside it. A failed fetch records `unknown`, which every gate treats as not on
  origin;
- one row per unit: verdict, each check's outcome with its exit code and the
  first 2,000 bytes of output, and the ledger links found;
- the receipt ID, `v-<time>-<hex>`, and the start and end times.

Each unit gets exactly one verdict. Checks the mode cannot run are left out; the
rest decide. The first row that applies wins.

| Verdict | Meaning |
| --- | --- |
| `not-run` | The mode can run none of the unit's checks. |
| `unchecked` | A time limit stopped a check, and no check that finished failed. |
| `regressed` | The previous receipt that decided the unit, for this plan and repository, marked it `shipped`, and this one would not. |
| `missing` | No runnable check passed. |
| `partial` | At least one runnable check passed and at least one failed. |
| `unlinked` | Every runnable check passed, but no commit is linked to the unit. |
| `shipped` | Every runnable check passed and at least one commit is linked to the unit. |

A `not-run` or `unchecked` row says nothing about the unit, so it never replaces
an earlier verdict. Each receipt stores the repository's common git directory and
normalized origin URL, so it still counts after its checkout is removed and in a
second clone. A damaged receipts file is an error, not an empty history.

`unlinked` is not proof of delivery. Nothing ties the passing code to the
dispatch that claimed it, so gates treat it like any other unshipped verdict. A
lead clears it with `plan links add`.
`shipped` under `--sha` with `not-run` checks left is
reported as `shipped (sha)`; only a `--live` receipt can mark a plan.

## Commit-to-unit links live in an Agent Ops ledger

Plan and unit IDs never go in commit messages. Agent Ops records each link in
`~/.local/state/agent-ops/verification/links.jsonl` with these fields: repo,
commit SHA, patch-id, plan path, unit ID, dispatch or run ID, recorded by, time,
and an optional `supersedes` link ID.

- **Who writes a link.** The dispatch command gains `--plan <path> --unit <id>`,
  which can repeat, and a run unit carries its plan and ID already. The
  integrator treats those claims as provisional links for the pre-merge gate,
  then records them against the landed commit when the merge lands. Both parts
  land in v5, before the gate can enforce.
- **Merged dispatch records.** A merged `dispatch_worktree` record that claimed
  a unit links it when the ledger has no row for that unit and dispatch. The
  commit is the landed commit recorded at merge time, or else a passed
  verification candidate that held work its target lacked. It must be in the
  checked commit and absent from the dispatch's base. No branch tip is used. A
  retracted ledger row still counts as a row, so a retraction is never undone.
  `plan links retract record:<dispatch>` retracts a link that came from a record.
- **Links are host state.** The ledger lives on the machine that integrates,
  like the other Agent Ops ledgers. `plan links export` and `plan links import`
  move links between machines as JSON lines. Tests and CI use fixture ledgers,
  never the live file.
- **Correction without rewriting history.** `agent-ops plan links add` and `plan
  links retract <link-id>` append a new line. A retraction names the link it
  cancels. Nothing edits an earlier line, and git history is never rewritten.
- **Rebases.** A link stores the commit's `git patch-id --stable`. When the
  stored SHA is not in the repo's history, resolution looks for a commit on the
  target branch with the same patch-id and dispatch ID. It matches the dispatch
  ID against the merge record that `dispatch_worktree` already keeps. A unique
  match becomes the resolved SHA, and the receipt shows both. No match, or more
  than one, leaves the link unresolved, and the unit's row says why.
- **Backfill.** `plan links add` accepts several commits for one unit. The pilot
  uses it to link the consolidation plan's existing commits.

## `plan verify` checks one commit or the live install

```text
agent-ops plan verify <plan> --sha <commit> [--contract <path>] [--repo <path>] [--unit <id> ...]
agent-ops plan verify <plan> --live [--contract <path>] [--repo <path>]
agent-ops plan receipts <plan> [--limit N]
```

`--sha` resolves the commit once, makes a detached scratch worktree of it, and
runs each unit's checks there. `--live` reads the commit that the installed
Agent Ops reports and runs `live` checks against the installed binary as well.
Both modes write a receipt and print a table of units and verdicts. The exit
code is 0 when every unit is `shipped` or `not-run`, 1 when any unit is
`partial`, `missing`, `unlinked` or `regressed`, and 2 for a bad plan or contract.

The contract comes from the plan file in the checked-out commit by default.
`--contract` reads it from another file instead, so a contract written today can
judge an older commit. The receipt records which source it used.

`--unit` limits a run to the named units. The pre-merge gate uses it. A limited
receipt records which units it covered and never sets plan status.

## Checks run in a scratch HOME the tool creates

The tool creates the scratch directories itself with Python's
`tempfile.mkdtemp`, under `TMPDIR`, which `just ci` and the worker environment
point at `/srv/scratch`. The worker never runs `mktemp` in its shell. That
fixes the blocked audit from `b-20261220-0843-ccda` without weakening the
read-only guard: `agent-ops plan verify` is one allowed command, and the guard
still refuses shell file writes. Each run gets:

- a detached worktree of the commit, removed afterwards;
- an empty `HOME` with `XDG_STATE_HOME`, `XDG_CONFIG_HOME` and `XDG_CACHE_HOME`
  inside it, so no check reads or writes live Agent Ops state;
- `wait-for-cpu` before the first `pytest` check when it is on `PATH`;
- a per-check timeout, 300 seconds by default, and a total of 30 minutes by
  default for the whole run, with each check's duration recorded in the receipt.
  A `live` check keeps its own per-check timeout even after the total is spent.
  The runner batches a plan's `pytest` nodes into one `pytest` call per plan.
  The lead revisits both limits after two observe-mode installs.

`--live` checks are the exception. They read the real installed binary, so the
contract may only use read-only commands for them. The contract module keeps an
allow-list of read-only Agent Ops subcommands and flags, such as `--help`,
`consolidate` without `--apply`, and `brief list`. `plan lint` refuses a `live`
check outside that list.

## Three gates read the receipts

Each gate starts in observe mode under `config.Config.mode(rule)`, like other
Agent Ops rules. The caller reads the mode. Observe records what the gate would
refuse and files one `info` brief. Enforce refuses.

### Pre-merge: claimed units must pass

When a dispatch or run unit with plan claims is ready to merge, the integrator
runs `plan verify --sha <prospective merge commit> --unit <claimed ids>`, with
the claims as provisional links. A claimed unit that is `partial`, `missing` or
`regressed` refuses the merge with a `plan-unit` lead hold. A claim that cannot
be verified, such as an unreadable ledger, a missing plan file or an unknown
unit, refuses the same way. A plan with no contract has nothing to check and
passes. The hold names the
unit, the failing checks and the receipt ID. A dispatch with no plan links skips
this gate.

### Pre-install: the candidate must be on origin and regress nothing

Before an install writes anything, the install path runs `plan verify --sha
<candidate>` for every plan in the repo that has a contract. It refuses when:

- the candidate is not reachable from `origin`'s default branch after a fetch;
- a unit regressed. That means the build installed right now shipped it, by that
  commit's own `--live` receipts, and the candidate does not. `--sha` runs,
  merge-gate runs and refused tries never count. If the installed build's own
  live check could not be completed, its receipt keeps what the build before it
  had shipped. A regressed unit is refused on every try until it ships again;
- the receipts file is damaged, or a time limit stopped a check of a plan the
  install is meant to deliver. The reason says it could not check. A time limit
  on any other plan prints a warning and does not refuse;
- a plan the install is meant to deliver has a unit that is not `shipped`. A unit
  whose checks are all `manual` or `live` cannot run yet, so it passes and is
  listed as left for post-install or the owner. Every
  install must pass `--delivers <plan>`, which can repeat, or `--delivers none`
  for an install that delivers no whole plan. The install refuses when the flag
  is missing, so a partial plan never ships silently. The installer prints
  partial plans either way and files no brief for them.

The same check covers each `docs/features/*.md` page. A feature page may carry
its own acceptance contract block, and the pre-install run treats it as a plan.
This replaces the audit's manual comparison of feature pages with `--help`
output.

### Post-install: the live receipt must match the candidate

After install, the install path runs `plan verify --live` for the same plans. It
compares each unit's verdict over the checks both modes ran with the pre-install
receipt, and requires every `live` check to pass. A failed `live` check, a
mismatch on a delivered plan, or a live commit that differs from the candidate
returns `refuse`. So does a gate that gives no result while the rule is set to
enforce. A `live` check that times out after install always refuses: a hanging
installed command is a broken install. Any other check that a time limit stopped
refuses only for a delivered plan. For other plans it prints a warning, unless
the live receipt shows the unit regressed. A mismatch on a plan that is not
delivered is also only a warning. The pre-install result carries the installed
commit's live verdicts, and the post-install run compares with those and nothing
older. Reinstalling an older build that lacks a unit the installed one shipped
is a regression too. Set the `pre-install` and `post-install` rules to `observe`
for that install.

`scripts/install.bash` runs this gate right after it links the command, before
it touches any agent host, timer or service. A refusal therefore only has to put
the command back. It restores the last completed install recorded in
`.install-revisions` that can still run, then the previous command, or removes
the command when there is neither. It then files a `blocker` brief with both
receipt IDs and leaves the plan status unchanged. The brief says so when the
command could not be restored.

An install that is interrupted or fails at an agent host also puts the previous
command back, unless that is the build of an unfinished install, and files a
blocker that names the hosts that may have moved. A marker file covers an
install that is killed, and records whether it may have changed the command and
which agent hosts. An item stays unproven until a later install or uninstall
covers it, or its host's program is no longer on the machine: each later install
reports it and never rolls back to the unproven build, until then.

## The tool sets `implemented`; people do not

A plan's frontmatter `status` becomes `implemented` only through `agent-ops plan
verify --live --mark`. It marks the plan only when every unit is `shipped`, the
live commit is on origin, and the run was not limited by `--unit`. The command
writes the change as a docs-only commit on a dispatch branch that cites the
receipt ID, so it merges through the normal path. Receipts match plans by
contract hash, so the commit that changes only the frontmatter still matches.
`plan lint` refuses `implemented` on a plan with a contract unless a `--live`
receipt with the same contract hash marked every unit `shipped`.

## Garden re-verifies implemented plans nightly

Once a night, garden runs `plan verify --live` for every `implemented` plan with
a contract. Any unit that is not `shipped` files one `blocker` brief for the
owning division, keyed by plan and unit so a repeat updates the same brief. The
run never changes plan status. The lead decides whether to fix forward or reopen
the plan.

## The three tiered-verification gaps

Triage `b-20261220-0851-415c` names three gaps in the tiered-verification plan,
from expert review `b-20261214-1056-395d`. This module closes all three.

- **G1, land and push protection.** After a deterministic merge lands on a local
  target, the integrator and `landing` ask `verification_push` whether the
  target must be pushed. If so, they set `LandOptions.push` and the push happens
  in `pipeline_git.fast_forward_land`, as it does today. `verification_push`
  then checks that the landed commit is on origin. It never pushes and never
  imports `pipeline_git`, so the module adds no import cycle. Nothing forces.
  Release tags and non-target refs still need `release_guard`'s `--allow-push`
  grants. A refused push, for example because origin moved, files one `blocker`
  brief and holds further merges to that target until a later push succeeds.
  Garden reports a repo whose local default branch, taken from `origin/HEAD` or
  else `master`, is ahead of origin and whose oldest unpushed commit is over one
  garden interval, one day, old. Each digest lists it. A message names it to
  each recipient once, counted when that recipient's notice is queued, and again
  only after the repo has been clean. It skips upstream clones and
  `recurrence_excluded_paths`. The pre-install gate's on-origin check is the
  backstop. Push stays inside the owner's standing grant for fast-forward
  pushes.
- **G2, post-merge Sprawl on run integration.** When a run's last unit lands on
  `run/<id>/integration`, the integrator runs `agent-practice-sprawl check
  --strict` on the integration tip before the run is offered for landing. A
  failure holds the run's landing with a `sprawl` lead hold. Per-unit Sprawl
  checks remain. This catches budget breaches that only appear when units
  combine.
- **G3, markdownlint parity.** The scoped `just docs-scoped` recipe runs the
  same Markdown checks as `just docs` (`agent-practice-docs check --strict`,
  `justfile:40-41`), with the same config, limited to changed paths. A test
  asserts that both recipes resolve to the same checker and config, so a config
  change cannot drift one from the other.

The tiered-verification plan's units t1 to t5 move into this module unchanged in
intent. They appear below as units v9 to v13. This plan
replaces it.

## Pilot: backfilled contract for the consolidation plan

The pilot backfills a contract for
`docs/plans/2026-12-20-garden-consolidation-and-filing-dedupe.md` and links its
existing commits on the integrating machine. Unit v4's acceptance check is that
`plan verify --sha 68e895e --contract <v4's plan file>` produces exactly the
expected verdicts below, because `68e895e` predates the contract. The check
reads the live links ledger on the integrating machine,
`~/.local/state/agent-ops/verification/links.jsonl`, not a fixture. v4 records
the consolidation commits there with `plan links add` before it runs the check,
because a unit with no link is `missing` whatever its checks say. Unit IDs match
that plan's work-unit table.

| Unit | Expected verdict at `68e895e` | Why |
| --- | --- | --- |
| 1. Keys and fixture | `partial` | `consolidate_keys.py` exists and `test_consolidate.py` passes, but the per-rule key test over real titles is absent. |
| 2. Inflow fix | `missing` | Neither promised test exists. Repair findings already key on owner and commit-free path labels in `_queue_batch` (`garden_recurrence_batch.py:55-67`), but other findings still go through `_queue_review`, which hashes the whole line (`:26`), and Sprawl intake in `garden._intake_line` (`garden.py:152`) still keys by repo. |
| 3. Plan and report | `shipped` | Report mode prints groups and counts, and `test_report_projects_counts_without_writing` passes. |
| 4. Apply, receipts, undo | `missing` | No `consolidate_store.py`, no `--apply`, no `undo`, no `merged_into`. |
| 5. Filing gate | `missing` | No `would-update` logging and no `--no-dedupe` flag. |
| 6. Garden wiring | `partial` | `garden_prune.py:219` calls `consolidate.garden_report` in report mode, the plan's first rollout stage. No test covers that call: `test_bounded_lists_and_garden_prune.py` and `test_garden.py` never mention consolidation. |

This differs from audit `b-20261220-0843-ccda`, which marked units 1 and 6
shipped. The audit checked module names and `--help` output, not the key tests
or wiring test the plan implied. So five units fail, not three. The lead dropped
the bare fixture-directory check and kept the real-titles key test, so unit 1
stays `partial` until that test exists. Unit 6 becomes `shipped` once a test
proves the call.

The contract block below goes into the consolidation plan in unit v4. Test node
IDs that do not exist yet are deliberate: they are the tests the plan promised,
and they fail until built.

```toml
[[unit]]
id = "1"
title = "Keys and fixture"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/consolidate_keys.py" },
  { kind = "pytest", node = "plugin/tests/test_consolidate.py::test_owner_handoffs_have_no_key" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_keys.py::test_every_rule_matches_real_titles" },
]

[[unit]]
id = "2"
title = "Inflow fix"
check = [
  { kind = "pytest", node = "plugin/tests/test_garden_recurrence.py::test_queue_review_same_path_new_commits_same_id" },
  { kind = "pytest", node = "plugin/tests/test_garden.py::test_sprawl_intake_keyed_by_rule_and_division" },
]

[[unit]]
id = "3"
title = "Plan and report"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/consolidate_cli.py" },
  { kind = "pytest", node = "plugin/tests/test_consolidate.py::test_report_projects_counts_without_writing" },
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "consolidate", "--help"], expect = "--division" },
]

[[unit]]
id = "4"
title = "Apply, receipts, undo"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/consolidate_store.py" },
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "consolidate", "--help"], expect = "--apply" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_store.py::test_undo_restores_bytes" },
]

[[unit]]
id = "5"
title = "Filing gate"
check = [
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "brief", "add", "--help"], expect = "--no-dedupe" },
  { kind = "pytest", node = "plugin/tests/test_consolidate_gate.py::test_refile_creates_no_new_open_item" },
]

[[unit]]
id = "6"
title = "Garden wiring"
check = [
  { kind = "path", path = "plugin/scripts/agent_ops/garden_prune.py" },
  { kind = "pytest", node = "plugin/tests/test_bounded_lists_and_garden_prune.py::test_upkeep_reports_consolidation" },
]
```

The `path` check for unit 6 is weak on purpose. It passes because the file
exists, and the missing test makes the unit `partial`. That is the honest state:
the code is wired, and nothing proves it.

## Implementation units

Each unit is one build dispatch, lands with `just ci` green, and has its own
acceptance check. `unassigned` stands for `agent_ops.verification` until the
charter is granted, because plan lint accepts only declared modules. v1 adds the
charter, so later units name the module.

| id | title | modules | depends_on | acceptance check |
| --- | --- | --- | --- | --- |
| v1 | Charter entry, contract parser, plan-lint refusal of units without checks | unassigned, agent_ops.cli | | `just test plugin/tests/test_verification_contract.py` passes: parses all five kinds, refuses a unit with no checks, a duplicate ID, a shell-string `argv` and a mismatch with the units table. `agent-practice-sprawl check --strict` passes with the new entry. |
| v2 | Commit-to-unit ledger, `plan links add/retract`, patch-id resolution | agent_ops.verification | v1 | `just test plugin/tests/test_verification_links.py` passes: a link survives a rebase by patch-id and dispatch ID, two candidates leave it unresolved, a retraction cancels without editing earlier lines. |
| v3 | Scratch runner, receipts and verdicts, `plan verify --sha` | agent_ops.verification, agent_ops.cli | v1, v2 | `just test plugin/tests/test_verification_run.py` passes: each verdict from fixture contracts, no write outside scratch HOME, a missing test node fails, `regressed` against a prior receipt. `agent-ops plan verify` runs in a worker pane under the read-only guard with no shell `mktemp`. |
| v4 | Pilot: consolidation contract and links | docs only | v3 | First, `plan links add` records the consolidation commits in the live ledger. Then `agent-ops plan verify docs/plans/2026-12-20-garden-consolidation-and-filing-dedupe.md --sha 68e895e` with `--contract` exits 1 with verdicts 1 `partial`, 2 `missing`, 3 `shipped`, 4 `missing`, 5 `missing`, 6 `partial`, reading the live ledger. A lead change to the consolidation plan's unit 1 is a separate docs dispatch with its own expected verdicts. The receipt ID is in the gate brief. |
| v5 | `--plan/--unit` on dispatch, provisional and landed links, pre-merge gate on both merge paths, observe mode | agent_ops.verification, agent_ops.dispatch_worktree, agent_ops.landing, agent_ops.dispatch | v3 | `just test plugin/tests/test_verification_gates.py` passes: a claim becomes a provisional link and a landed link on merge; a claimed passing unit is `shipped` at the gate; a claimed `partial` unit records a would-refuse entry and one `info` brief in observe, and holds with `plan-unit` in enforce; a dispatch with no links is untouched. |
| v6 | Land and push protection (G1) | agent_ops.verification, agent_ops.landing, agent_ops.dispatch_worktree | v1 | `just test plugin/tests/test_verification_push.py` passes against a bare-repo origin: an integrator merge and a `pipeline` land are both pushed; a moved origin is not forced, files one blocker, and holds the next merge until a push succeeds. |
| v7 | Pre-install and post-install gates, `--live`, rollback in `scripts/install.bash` and `tests/install-smoke.bash` | agent_ops.verification, agent_ops.release | v3, v6 | `just test-install` and `just test plugin/tests/test_verification_install.py` pass: a candidate not on origin, or with a failed fetch, is refused; a regressed unit is refused; a unit with a `live` check does not count as a mismatch; a post-install mismatch rolls back and files a blocker. |
| v8 | `--mark` sets `implemented`; plan lint refuses hand edits; nightly garden re-verify | agent_ops.verification, agent_ops.garden | v7 | `just test plugin/tests/test_verification_status.py plugin/tests/test_garden.py` passes: `--mark` refuses unless all shipped on an on-origin live commit; a frontmatter-only change keeps the contract hash; a non-shipped unit on an implemented plan files one keyed blocker and a second night updates it. |
| v9 | Diff tier and scoped recipe, `agent-ops verify` (tiered t1), markdownlint parity (G3) | agent_ops.verification, agent_ops.cli | v1 | `just test plugin/tests/test_verification_tier.py plugin/tests/_decision_helpers.py plugin/tests/_prebrief_helpers.py plugin/tests/test_brief_self_echo.py plugin/tests/test_chat.py plugin/tests/test_claims.py plugin/tests/test_cli.py plugin/tests/test_divisions.py plugin/tests/test_fleet.py plugin/tests/test_host_clean.py plugin/tests/test_host_pin.py plugin/tests/test_layout_auto.py plugin/tests/test_message.py plugin/tests/test_message_receipts.py plugin/tests/test_offload_default.py plugin/tests/test_offload_schedule.py plugin/tests/test_offload_sync.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_plugin_scope.py plugin/tests/test_prebrief_audit.py plugin/tests/test_reconcile.py plugin/tests/test_spawn.py plugin/tests/test_sprawl_grant.py plugin/tests/test_standing_desk.py plugin/tests/test_summary.py plugin/tests/test_transcript_archive.py plugin/tests/test_units.py plugin/tests/test_usage_breakdowns.py` passes, including `test_verification_tier.py::test_docs_scoped_matches_just_docs`. |
| v10 | Run scoped evidence on both merge paths (tiered t2) | agent_ops.verification, agent_ops.dispatch_worktree, agent_ops.landing | v9 | `just test plugin/tests/test_verification_tier.py plugin/tests/_clean_helpers.py plugin/tests/test_claims.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_dispatch_release.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_fleet.py plugin/tests/test_folder_trust.py plugin/tests/test_grok_startup.py plugin/tests/test_guards.py plugin/tests/test_herdr_launch.py plugin/tests/test_integrate.py plugin/tests/test_merge_holds.py plugin/tests/test_message_pointer.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pipeline.py plugin/tests/test_preempt.py plugin/tests/test_reconcile.py plugin/tests/test_rotation_guard.py plugin/tests/test_skeleton_stall.py plugin/tests/test_stop_defer.py plugin/tests/test_token_usage.py plugin/tests/test_units.py` passes, with tiered plan t2's behavior. |
| v11 | Batch verification and red-batch recovery (tiered t3), post-merge Sprawl on run integration (G2) | agent_ops.verification, agent_ops.dispatch_worktree, agent_ops.landing, agent_ops.workers | v10 | `just test plugin/tests/test_verification_batch.py plugin/tests/_clean_helpers.py plugin/tests/test_claims.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_dispatch_release.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_fleet.py plugin/tests/test_folder_trust.py plugin/tests/test_grok_startup.py plugin/tests/test_guards.py plugin/tests/test_herdr_launch.py plugin/tests/test_integrate.py plugin/tests/test_merge_holds.py plugin/tests/test_message_pointer.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pipeline.py plugin/tests/test_preempt.py plugin/tests/test_reconcile.py plugin/tests/test_rotation_guard.py plugin/tests/test_skeleton_stall.py plugin/tests/test_spawn.py plugin/tests/test_stop_defer.py plugin/tests/test_token_usage.py plugin/tests/test_units.py` passes, with tiered plan t3's behavior and `test_verification_batch.py::test_run_integration_sprawl_failure_holds_landing`. |
| v12 | Exact full result at install and release (tiered t4) | agent_ops.release | v7, v11 | `just test-install test plugin/tests/test_verification_install.py plugin/tests/test_release_guard.py plugin/tests/test_dispatch_release.py plugin/tests/test_config.py plugin/tests/test_projects_root.py` passes, with tiered plan t4's behavior. |
| v13 | Worker prompt guidance (tiered t5), including `--plan/--unit` | agent_ops.dispatch_worktree, agent_ops.workers | v5, v10, v11, v12 | `just test plugin/tests/_clean_helpers.py plugin/tests/test_clean_hold.py plugin/tests/test_cleanup.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dispatch_cleanup.py plugin/tests/test_dispatch_release.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_executor_recovery.py plugin/tests/test_folder_trust.py plugin/tests/test_grok_startup.py plugin/tests/test_guards.py plugin/tests/test_herdr_launch.py plugin/tests/test_integrate.py plugin/tests/test_merge_holds.py plugin/tests/test_message_pointer.py plugin/tests/test_offload.py plugin/tests/test_offload_return.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pipeline.py plugin/tests/test_preempt.py plugin/tests/test_rotation_guard.py plugin/tests/test_spawn.py plugin/tests/test_stop_defer.py plugin/tests/test_token_usage.py` passes, with tiered plan t5's behavior, and the rendered prompt names the dispatch's claimed units. |
| v14 | Knowledge proposal for the acceptance rule | none | v4, v8 | `knowledge-remember propose plan-acceptance-gates --target agents/projects/agent-practice.md` files a proposal that cites the 8b8fc68 failure and the v4 receipt; read it with `git -C ~/.agents/common show 0a19791`. After approval (`9cdd3dc`), `grep -n '^## Accept a plan before it ships' ~/.agents/common/agents/projects/agent-practice.md` finds the live rule. `knowledge-remember show` reads facts only, so it is not the proof. |

The v9 to v13 commands list the test files that import each touched module,
measured at master `a5f94d6`. Before dispatching a unit, re-run
`agent-practice-sprawl plan-lint` and remeasure them. v14 runs last because the
rule should cite a working gate.

## The charter request

One new module replaces the tiered plan's 740-line proposal. The lead approves
it with independent expert review under owner ruling `b-20261215-0019-6c56`.

```toml
[[module]]
name = "agent_ops.verification"
paths = ["plugin/scripts/agent_ops/verification*.py"]
tests = ["plugin/tests/test_verification*.py"]
budget_lines = 2550
reason = "Whole-plan proof and tiered verification (docs/plans/2026-12-20-plan-verification.md); about 2,210 planned source and test lines plus 15%."
owns = "Plan acceptance contracts, the commit-to-unit ledger, scratch check runs and receipts, pre-merge, pre-install and post-install gates, land-and-push protection, diff tiers and post-merge batch verification."
capabilities = ["subprocess"]
may_import = ["agent_ops.tools", "agent_ops.divisions", "agent_ops.module_scope", "agent_ops.units"]
consumers = ["agent_ops.cli", "agent_ops.dispatch_worktree", "agent_ops.landing", "agent_ops.pipeline", "agent_ops.release", "agent_ops.garden"]
```

The cap is a ceiling. v1 sets it at 2,550. Each later unit reports its measured
source and test lines in its gate brief, and the plan's totals are checked
against those reports. New import edges: `cli`, `dispatch_worktree`, `landing`,
`pipeline`, `release` and `garden` to `verification`, and `verification` to
`units`. Add `agent_ops.verification` to the `consumers` of its four imports in
v1. Existing-module raises from the tiered plan's `Budget raises and import
edges by unit` section carry over to v10 to v12 and must be remeasured, because
master has moved since `a7234ca`.

## Planned lines

| Unit | Source | Tests |
| --- | --: | --: |
| v1 | 120 | 120 |
| v2 | 110 | 130 |
| v3 | 180 | 190 |
| v4 | 0 | 0 |
| v5 | 60 | 90 |
| v6 | 60 | 90 |
| v7 | 110 | 140 |
| v8 | 70 | 90 |
| v9 to v13, in this module | 400 | 245 |

v1 to v8 are about 710 source and 850 test lines, 1,560 in all. The tiered units
add 645 lines to this module. Its source is t1's 190, t2's 60 and t3's 150. Its
tests are t1's 155 and t3's 90. That makes 345 lines from t1 (190 + 155) and 240
from t3 (150 + 90), plus 60 from t2. So the module's files total about 2,205
lines; 15% margin gives the 2,550 cap. The tiered plan's other lines, about 525
of its 1,170, land in existing modules under their own grants.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation adds one
module, `agent_ops.verification`, no service, two append-only JSONL stores, and
no new layer.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Design only; `agent_ops.verification` is requested above. |
| New external services or daemons | 0 | 0 | 0 | Checks run inside existing commands, merges, installs and garden. |
| New protocols or wire formats | 0 | 0 | 0 | Receipts and links are JSON lines; the contract is a TOML block in Markdown. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One parser, one runner and plain functions the callers ask. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: contracts parse with `tomllib`, checks run with `subprocess` and
`pytest` node IDs, rebase matching uses `git patch-id`, and scratch directories
use `tempfile`. Test traceability tools such as requirement-tracing plugins tie
tests to IDs inside the code, which `h-20261220-0847-3e40` rules out for commit
metadata and which would not cover CLI, path or live checks.

## Enforce-mode acceptance rehearsal after v8

Before turning on enforcement, rehearse the three gates in an isolated install
against one on-origin plan with a complete acceptance contract. Record the
candidate commit, contract, configuration, commands, receipts and results in the
gate brief. The rehearsal must show:

- A passing claimed merge and install: every claimed and delivered unit is
  `shipped`, the pre-install and live receipts agree, and all live checks pass.
- A partial claimed unit: enforce mode holds the merge and identifies the failed
  checks and receipt. The claim uses the existing dispatch and link ledger,
  without commit trailers.
- Feature documentation and CLI drift: a feature page contract checks the
  promised CLI behavior; changing that behavior makes the pre-install gate
  refuse the delivered plan.
- Changed or missing live evidence: the post-install gate detects a failed live
  check or a changed live commit. It refuses, rolls back to the previous
  install, and files a blocker with both receipt IDs.
- A pre-install receipt unit absent from the post-install receipt: an automated
  test must reject the incomplete comparison, roll back, and file the blocker
  with both receipt IDs.

Keep enforcement off until all cases pass. Track v11 to v14 separately; the
rehearsal does not replace their acceptance checks.

`plugin/tests/test_install_rehearsal.py` runs these cases. Each test uses the real
`install.sh`, a scratch HOME and a local bare origin, with all three rules set to
enforce. The case for an absent unit edits the pre-install result, because both
receipts read the contract from the same commit and cannot differ on their own.

## Rollout

1. Land v1 to v4. Run the pilot and confirm the verdicts.
2. Land v5 to v8 in observe mode. Watch two installs and one week of nightly
   runs for false refusals.
3. The lead turns on enforce for `plan-unit`, `pre-install` and `post-install`
   one rule at a time. G1 push is on from v6, because pushing a fast-forward is
   already granted.
4. Land v9 to v13 under the tiered plan's opt-in policy.
5. File v14. Then backfill contracts for other agent-practice repos' active
   plans, one docs-only dispatch per repo.

## Lead decisions

The lead, `practice:ovr`, accepted review `b-20261220-0914-be5e` in full,
recorded in `b-20261220-0914-dfdd`. The review's six required changes are
applied above. The three open questions were settled as follows.

- **Consolidation unit 1.** Drop the bare fixture-directory check and keep the
  real-titles key test. Unit 1 stays `partial` until that test exists. Unit 6
  still needs a wiring test.
- **`--delivers`.** Required on every install. An install that delivers no whole
  plan passes `--delivers none` explicitly.
- **Time limits.** 30 minutes in total and 300 seconds per check. Receipts
  record each check's duration, `pytest` nodes are batched per plan, and the
  lead revisits the limits after two observe-mode installs.

## Acceptance contract

Three units need a note.

- **v4** has no executable check. Its pilot commit `68e895e` is not in the published
  history, so nobody can rerun those verdicts. The reviewer relies on the receipt
  recorded before publication, `v-20261220-1616-9e62`.
- **v7** names two of the install rehearsals, one that passes and one that rolls
  back. CI runs the rest, so the plan's one `pytest` batch stays inside its time
  limit.
- **v14** is a rule in another repository, which no check kind can read.

A manual unit reports `not-run`, so `--mark` refuses this plan while v4 and v14
stay manual.

```toml
[[unit]]
id = "v1"
title = "Contract parser and plan lint"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_contract.py::test_all_kinds" },
  { kind = "pytest", node = "plugin/tests/test_verification_contract.py::test_numbered_units" },
  { kind = "pytest", node = "plugin/tests/test_verification_contract.py::test_invalid_checks" },
  { kind = "pytest", node = "plugin/tests/test_verification_contract.py::test_duplicate_table_id" },
  { kind = "pytest", node = "plugin/tests/test_verification_contract.py::test_lint_exit_status" },
]

[[unit]]
id = "v2"
title = "Commit-to-unit ledger"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_links.py::test_add_records_patch_id_and_fields" },
  { kind = "pytest", node = "plugin/tests/test_verification_links.py::test_link_survives_rebase_by_patch_id_and_dispatch" },
  { kind = "pytest", node = "plugin/tests/test_verification_links.py::test_two_patch_id_candidates_leave_link_unresolved" },
  { kind = "pytest", node = "plugin/tests/test_verification_links.py::test_retract_cancels_without_editing_earlier_lines" },
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "plan", "links", "--help"], expect = "retract" },
]

[[unit]]
id = "v3"
title = "Scratch runner, receipts and verdicts"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_run.py::test_fixture_contract_gives_each_verdict" },
  { kind = "pytest", node = "plugin/tests/test_verification_run.py::test_missing_test_node_fails_and_partial_counts_passes" },
  { kind = "pytest", node = "plugin/tests/test_verification_run.py::test_regressed_against_prior_receipt" },
  { kind = "pytest", node = "plugin/tests/test_verification_run.py::test_checks_write_only_inside_scratch_home" },
  { kind = "pytest", node = "plugin/tests/test_verification_run.py::test_verdict_table_order" },
  { kind = "pytest", node = "plugin/tests/test_verification_run.py::test_read_only_guard_allows_plan_verify" },
]

[[unit]]
id = "v4"
title = "Pilot contract and links"
check = [
  { kind = "manual", reviewer = "practice:ovr" },
]

[[unit]]
id = "v5"
title = "Claims, links and the pre-merge gate"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_gates.py::test_dispatch_cli_parses_repeatable_plan_and_unit" },
  { kind = "pytest", node = "plugin/tests/test_verification_gates.py::test_passing_claim_is_shipped_at_gate_and_lands_link" },
  { kind = "pytest", node = "plugin/tests/test_verification_gates.py::test_partial_unit_observe_records_would_refuse_and_info_brief" },
  { kind = "pytest", node = "plugin/tests/test_verification_gates.py::test_partial_unit_enforce_holds_with_plan_unit" },
  { kind = "pytest", node = "plugin/tests/test_verification_gates.py::test_dispatch_without_plan_links_is_untouched" },
  { kind = "pytest", node = "plugin/tests/test_run_unit_gates.py::test_run_unit_missing_its_check_is_held_and_backed_out" },
  { kind = "pytest", node = "plugin/tests/test_run_unit_gates.py::test_run_unit_passing_its_check_merges_and_is_linked" },
]

[[unit]]
id = "v6"
title = "Land and push protection"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_push.py::test_integrator_merge_pushes_to_origin" },
  { kind = "pytest", node = "plugin/tests/test_verification_push.py::test_pipeline_land_pushes_to_origin_without_opt_in_flag" },
  { kind = "pytest", node = "plugin/tests/test_verification_push.py::test_moved_origin_not_forced_files_blocker_and_holds_next_merge" },
  { kind = "pytest", node = "plugin/tests/test_garden_archive.py::test_repo_ahead_of_origin_for_an_interval_is_reported" },
]

[[unit]]
id = "v7"
title = "Pre-install and post-install gates"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_install.py::test_pre_install_refuses_candidate_not_on_origin" },
  { kind = "pytest", node = "plugin/tests/test_verification_install.py::test_pre_install_refuses_failed_fetch" },
  { kind = "pytest", node = "plugin/tests/test_verification_install.py::test_pre_install_refuses_missing_delivers_and_regression" },
  { kind = "pytest", node = "plugin/tests/test_verification_install.py::test_post_install_live_check_not_mismatch_and_failure_refuses" },
  { kind = "pytest", node = "plugin/tests/test_verification_install.py::test_timeout_on_a_plan_not_delivered_only_warns" },
  { kind = "pytest", node = "plugin/tests/test_install_rehearsal.py::test_claimed_merge_then_matching_install_passes" },
  { kind = "pytest", node = "plugin/tests/test_install_rehearsal.py::test_failed_live_check_rolls_back_command_and_hosts" },
  { kind = "live", argv = ["agent-ops", "--help"], expect = "usage: agent-ops" },
]

[[unit]]
id = "v8"
title = "Tool-set status and nightly re-verify"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_status.py::test_mark_commits_status_on_a_branch_when_every_unit_shipped" },
  { kind = "pytest", node = "plugin/tests/test_verification_status.py::test_mark_refuses_a_unit_that_is_not_shipped" },
  { kind = "pytest", node = "plugin/tests/test_verification_status.py::test_mark_refuses_a_live_commit_not_on_origin" },
  { kind = "pytest", node = "plugin/tests/test_verification_status.py::test_lint_refuses_hand_set_implemented_until_a_marking_receipt" },
  { kind = "pytest", node = "plugin/tests/test_verification_status.py::test_frontmatter_only_change_keeps_the_contract_hash" },
  { kind = "pytest", node = "plugin/tests/test_garden.py::test_garden_reverify_files_one_keyed_blocker_and_updates_it" },
]

[[unit]]
id = "v9"
title = "Diff tier, scoped recipe and Markdown parity"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_docs_only_tier_skips_pytest_and_smoke" },
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_localized_internal_edit_and_docs" },
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_imported_name_edit_forces_full" },
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_unmapped_policy_mode_and_thresholds_force_full" },
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_missing_and_invalid_policy" },
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_docs_scoped_matches_just_docs" },
  { kind = "cli", argv = ["plugin/scripts/agent-ops", "verify", "--help"], expect = "--candidate" },
]

[[unit]]
id = "v10"
title = "Scoped evidence on both merge paths"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_run_merge_evidence_pass_fail_and_holds" },
  { kind = "pytest", node = "plugin/tests/test_verification_tier.py::test_dispatch_worktree_merge_runs_scoped_evidence" },
  { kind = "pytest", node = "plugin/tests/test_run_unit_gates.py::test_run_unit_failing_scoped_evidence_is_blocked" },
]

[[unit]]
id = "v11"
title = "Batch verification and post-merge Sprawl"
check = [
  { kind = "pytest", node = "plugin/tests/test_verification_batch.py::test_run_integration_sprawl_failure_holds_landing" },
  { kind = "pytest", node = "plugin/tests/test_verification_batch.py::test_dispatch_batch_checks_only_final_tip_and_preserves_worker_refs_until_resolved" },
  { kind = "pytest", node = "plugin/tests/test_verification_batch.py::test_batch_unsafe_revert_queues_one_fixup_and_holds_new_merges" },
  { kind = "pytest", node = "plugin/tests/test_verification_batch.py::test_registered_run_completes_only_after_exact_batch_result" },
  { kind = "pytest", node = "plugin/tests/test_verification_batch_recovery.py::test_failed_original_fixup_rollback" },
]

[[unit]]
id = "v12"
title = "Exact full result at install and release"
check = [
  { kind = "pytest", node = "plugin/tests/test_dispatch_release.py::test_release_requires_exact_latest_full_result" },
  { kind = "pytest", node = "plugin/tests/test_install_rehearsal.py::test_install_needs_a_full_result_for_the_exact_commit" },
]

[[unit]]
id = "v13"
title = "Worker prompt guidance"
check = [
  { kind = "pytest", node = "plugin/tests/test_run_unit_gates.py::test_worker_prompt_names_the_claimed_units" },
]

[[unit]]
id = "v14"
title = "Knowledge proposal for the acceptance rule"
check = [
  { kind = "manual", reviewer = "practice:ovr" },
]
```
