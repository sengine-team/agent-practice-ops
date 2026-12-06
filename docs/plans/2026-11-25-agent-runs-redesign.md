---
kind: plan
status: implemented
created: 2026-11-25
last_verified: 2026-11-25
---

# agent_runs redesign: split the module into seven chartered modules

**Approved by the owner on 2026-12-02 and carried out in `agent-practice-sprawl.toml`.** [Decision record 0002](../adr/0002-split-agent-runs-into-seven-modules.md#decision-outcome) lists what changed at approval: `sprawl_api.py` joined `agent_runs.units`, the limits were measured again, and `may_import` charters replaced the dated exceptions and the import-linter contract. The steps below describe the original proposal.

This plan replaces the `agent_runs` module with seven modules of 134 to 2,298 source lines each, all under the 2,500-line soft target. No file moves and no code changes. The current module holds 8,491 source lines in 29 Python files. That is over decision 52's 4,000-line ceiling, and it passes only under a sign-off that expires on 2026-12-24 (decision 54).

Step 1 rewrites the charters and records each of the 47 imports that now cross a module line as a dated exception. Step 2 adds an import contract that enforces the allowed imports.

## Goal

Replace the `agent_runs` catch-all charter with seven charters that list their files, before the ceiling sign-off expires on 2026-12-24. Each module stays under 2,500 source lines, with its limit at its measured size plus 15%. All 47 crossing imports point downward through one layer order, and import-linter enforces it.

## Architecture

Layers from the bottom:

- `agent_runs.tools`: running outside programs and git, and typed JSON.
- `agent_runs.base`: run records, session state and binding.
- `agent_runs.units` and `agent_runs.rules`: a parallel run's units, ledger and claims, and the stop rules. Neither imports the other.
- `agent_runs.workers`: spawning, merging and draining workers.
- On top, `agent_runs.cli` and `agent_runs.hook`: the command line and the hook. Neither imports the other.

## Tech Stack

Python 3 under uv, `sprawl.toml` charters and `[[exception]]` entries, sprawl's `check`, `measure`, `update`, `exceptions --propose` and `accept exceptions`, and import-linter, already a development dependency (decision 53).

## Agent Index

- **Kind:** plan
- **Status:** implemented
- **Read when:** splitting agent_runs, placing a new agent-runs file, or checking an agent_runs module's charter
- **Search terms:** agent_runs redesign, agent_runs.base, agent_runs.rules, agent_runs.units, agent_runs.workers, agent_runs.hook, agent_runs.cli, ceiling sign-off, decisions 52 and 54

## The audit verdict for agent_runs is split

sprawl-audit gives `agent_runs` the verdict **split**, at row 4 of its table: the module has a `module-surface` finding, and no stronger row matches. The audit ran at master 9b3a89d with the installed sprawl.

- **The real baseline hides the module.** `sprawl check --full --format json --no-update` reports only three findings for it:
  - `module-budget agent_runs`, 22,404 lines of budget 22,931;
  - `no-charter agent_runs`, because `owns` is empty;
  - one `arch-middle-man` warning on `modules.py::ModuleMap`.

  The module has been in the baseline since `init`.
- **An emptied baseline shows 70 findings.** On a clone with the baseline's hidden sections emptied, the same check reports 25 `smell-too-many-parameters`, 14 `smell-file-complexity`, 11 `smell-too-many-returns`, 9 `smell-cognitive-complexity`, 6 `smell-swallowed-exception`, 2 `arch-passthrough`, 1 `smell-vague-name`, 1 `arch-middle-man` and `module-surface agent_runs::cli 20`. The verdict comes from the last one.
- **The verdict table cannot see the module's halves.** `measure --json` gives `agent_runs` 1 cluster and no prefix groups, and the full check reports no `module-cochange` pair inside it. The 29 files form one connected import graph, so the cluster signal counts one group. The graph still has a clear seam, described below.
- **The limit was never raised.** `git log --follow -p -- sprawl.toml` shows one change to `agent_runs`' `budget_lines`, from 9,547 to 22,931 in 193e8f2 on 2026-11-24. Its comment says it took over the module's test lines when the shared tests module went (decision 39). That is a transfer, not a raise.
- **Three inputs are missing.** No portfolio `latest.json` exists, no `agent-runs events` line in 30 days mentions this repo, and no session-audit report was named.

### Where the hidden findings sit

67 of the 70 findings fall inside the seven proposed modules: 26 in `agent_runs.hook`, 12 in `agent_runs.workers`, 10 in `agent_runs.units`, 7 in `agent_runs.cli`, 6 in `agent_runs.rules` and 6 in `agent_runs.base`. The other three are `module-surface agent_runs::cli`, a `smell-swallowed-exception` in `hooks/common/hook.py::_run`, which is in `agent-runs-hooks`, and a `smell-too-many-returns` in `tests/test_spawn.py`.

The most-changed files in the last 6 months are `hook.py` with 26 commits, `runs.py` with 21, `cli.py` with 19, `hosts.py` with 13 and `decide.py` with 11. This plan fixes none of these findings. It gives each one a smaller module to be fixed in.

## The seven new modules

The import graph has two halves that meet in only three files: `hook.py`, `scope_gate.py` and `cli.py`.

- **The first half** is the original agent-runs. It decides whether one session's run continues, and it holds the run records, the stop rules and the hook that applies them.
- **The second half** was added later for parallel runs. It splits a run into units, claims them, spawns workers, merges their branches and drains the run.

The hook, the parallel-run gate in `scope_gate.py` and the command line use both halves.

| Module | Proposed `owns` | Capabilities | Source lines | Test lines | Measured | Limit |
|---|---|---|---|---|---|---|
| `agent_runs.tools` | Running outside programs, and git under one time budget per hook call, as values tests can fake, and narrowing what json.loads returns without cast. | subprocess | 134 | 0 | 134 | 155 |
| `agent_runs.base` | Run records and session state, the short declaration format, binding a session to a run and adopting runs the owner started elsewhere, and where agent-runs keeps its files. | database | 986 | 637 | 1,623 | 1,867 |
| `agent_runs.rules` | The stop rules and the owner's settings for them: counting a session's progress, repeated gate failures and time, and deciding whether a hook call continues, pauses or ends the run. | none | 898 | 5,645 | 6,543 | 7,525 |
| `agent_runs.units` | A parallel run's units and the owner's approval of its plan, the ledger, claims with leases and the scope they grant, the integration branch, conflict detection, and which sprawl module a path belongs to. | none | 1,778 | 1,831 | 3,609 | 4,151 |
| `agent_runs.workers` | Starting a worker session for each unit, merging done units through the integrator's queue, and watching and winding down a parallel run. | subprocess | 1,514 | 2,227 | 3,741 | 4,303 |
| `agent_runs.hook` | Answering each host's hook call: turning Claude, Codex and Grok hook JSON into events, recognising gate commands, applying the stop rules and the parallel-run gates, telling the owner, and replying to the host. | subprocess | 2,298 | 3,271 | 5,569 | 6,405 |
| `agent_runs.cli` | The agent-runs command line: declaring, inspecting, resuming and ending runs, and the commands for parallel runs. | subprocess | 883 | 302 | 1,185 | 1,363 |

"Measured" is `module_lines` from `sprawl measure --json` on a clone with these charters: source plus the tests each module claims. "Limit" is measured plus 15%, rounded up, as scope-budget sets a split module's limit; decision 53 set the same rule for the sprawl core. The capabilities are the ones the same check found in each module's files.

### Why seven modules, not six

The first design had six modules. `gates.py`, `notify.py` and `adopt.py` sat in `rules`, and the three helpers in `tools` sat in `base`. Simulating its step 1 in the order this plan uses, update before accept, made `base` and `rules` both `refactor-due`, which fails in enforce mode. Each scored 3:

- **2 for clusters.** 4 groups of files that do not import each other, over 6 and 7 files. This signal scores every time a module of 5 or more files has more than 0.2 groups per file.
- **1 for co-change.** Pairs of files that changed together inside `agent_runs`, such as `hook.py` and `runs.py` with 15 shared commits, are new pairs once they sit in two modules.

The cluster score would never go away, so the next co-change pair would make either module `refactor-due` again.

This design removes the cluster score instead. Only hook files use `gates.py` and `notify.py`, so they go to `hook`. `adopt.py` binds sessions to runs, so it goes to `base`. The three leaf helpers form `tools`. Every module now has fewer than 5 files, or files that all import each other. With this design, the same simulation passed with no finding for any `agent_runs` module.

### Limit totals

The seven limits total 25,769 lines, against the old limit of 22,931. That is 2,838 more lines of room, all visible in `sprawl.toml`, and question 2 asks the owner to approve it. The seven modules measure 22,404 lines together, the same as `agent_runs` today.

`agent_runs.rules` and `agent_runs.hook` are large in total only because of test fixtures. `rules` claims the three recorded-run fixtures that `test_decide.py` replays, 4,787 lines. `hook` claims the 51 host-payload fixtures, 1,325 lines. The ceiling counts source lines, so neither comes near it.

### What would break if each module were deleted

- **`agent_runs.tools`:** five modules use these three leaf files. Folded into `base`, they would make it a module of 5 or more loose files, which the cluster signal scores. It earns its place only as long as that rule stands; question 3 asks about it.
- **`agent_runs.base`:** every module but `tools` imports it. Deleting it would put run records and the session store into five modules.
- **`agent_runs.rules`:** the hook and the command line both read its decisions. Without it the hook would hold the rules, and `cli.py` would import the hook to explain a pause.
- **`agent_runs.units`:** the hook, the workers and the command line all read units and claims. Without it, `scope_gate.py` and `spawn.py` would each carry their own claim logic.
- **`agent_runs.workers`:** spawning, merging and draining change together, and only for parallel runs. Folding them into `units` would make a 3,292-line module, over the soft target.
- **`agent_runs.hook`:** the only entry point the hosts call. Its files import every lower module, and nothing imports them, so it is the natural top.
- **`agent_runs.cli`:** the only entry point the owner types. As with the hook, nothing imports it.

## Charters before and after

This is the entry step 1 removes, as it stands at 9b3a89d:

```toml
[[module]]
name = "agent_runs"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/**", "marketplace/plugins/agent-runs/scripts/**"]
tests = ["marketplace/plugins/agent-runs/tests/**", "marketplace/plugins/agent-runs/**/tests/**", "marketplace/plugins/agent-runs/**/test_*.py", "marketplace/plugins/agent-runs/**/*_test.py", "marketplace/plugins/agent-runs/**/*.test.*", "marketplace/plugins/agent-runs/**/*.spec.*"]
# raised by decision 39 from 9,547 by 13,384, the measured lines of the tests this module now counts (tests = [...]); the shared tests module is gone
budget_lines = 22931
reason = "Set by growth-check init 2026-11-23: current size plus 15%. Owner to review."
owns = ""
capabilities = ["database", "subprocess"]
consumers = []
# owner sign-off under decisions 52 and 54: over the 4,000-line ceiling until a redesign; it lapses after 2026-12-24
ceiling_signoff = { date = 2026-11-24, reason = "owner sign-off pending a redesign, decision 54", expires = 2026-12-24 }
```

These are the seven entries step 1 adds. `agent_runs.rules` must come before `agent_runs.hook` in `sprawl.toml`. A test file counts in the first module whose `tests` match it, and the three recorded-run fixtures match both `rules` and the `fixtures/**` glob in `hook`. The other entries may go in any order.

```toml
[[module]]
name = "agent_runs.tools"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/jsontypes.py", "marketplace/plugins/agent-runs/scripts/agent_runs/commands.py", "marketplace/plugins/agent-runs/scripts/agent_runs/gitrun.py"]
tests = []
# split from agent_runs by the agent_runs redesign (ADR 0002); budget is the measured size plus 15%, rounded up
budget_lines = 155
reason = "Split from agent_runs along the sprawl-audit verdict split (ADR 0002); budget at its measured size, source plus tests (decision 39), plus 15%, as scope-budget sets a split module."
owns = "Running outside programs, and git under one time budget per hook call, as values tests can fake, and narrowing what json.loads returns without cast."
capabilities = ["subprocess"]
consumers = ["agent_runs.cli", "agent_runs.hook", "agent_runs.rules", "agent_runs.units", "agent_runs.workers"]

[[module]]
name = "agent_runs.base"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/__init__.py", "marketplace/plugins/agent-runs/scripts/agent_runs/declare.py", "marketplace/plugins/agent-runs/scripts/agent_runs/runs.py", "marketplace/plugins/agent-runs/scripts/agent_runs/paths.py", "marketplace/plugins/agent-runs/scripts/agent_runs/adopt.py"]
tests = ["marketplace/plugins/agent-runs/tests/test_declare.py", "marketplace/plugins/agent-runs/tests/test_runs.py", "marketplace/plugins/agent-runs/tests/test_adopt.py", "marketplace/plugins/agent-runs/tests/conftest.py", "marketplace/plugins/agent-runs/tests/test_agent_runs_pytest_timeout.py"]
# split from agent_runs by the agent_runs redesign (ADR 0002); budget is the measured size plus 15%, rounded up
budget_lines = 1867
reason = "Split from agent_runs along the sprawl-audit verdict split (ADR 0002); budget at its measured size, source plus tests (decision 39), plus 15%, as scope-budget sets a split module."
owns = "Run records and session state, the short declaration format, binding a session to a run and adopting runs the owner started elsewhere, and where agent-runs keeps its files."
capabilities = ["database"]
consumers = ["agent_runs.cli", "agent_runs.hook", "agent_runs.rules", "agent_runs.units", "agent_runs.workers"]

[[module]]
name = "agent_runs.rules"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/decide.py", "marketplace/plugins/agent-runs/scripts/agent_runs/signature.py", "marketplace/plugins/agent-runs/scripts/agent_runs/config.py", "marketplace/plugins/agent-runs/scripts/agent_runs/progress.py"]
tests = ["marketplace/plugins/agent-runs/tests/test_config.py", "marketplace/plugins/agent-runs/tests/test_decide.py", "marketplace/plugins/agent-runs/tests/test_signature.py", "marketplace/plugins/agent-runs/tests/fixtures/codex-31h.json", "marketplace/plugins/agent-runs/tests/fixtures/overnight-2026-11-22.json", "marketplace/plugins/agent-runs/tests/fixtures/sdd-307.json"]
# split from agent_runs by the agent_runs redesign (ADR 0002); budget is the measured size plus 15%, rounded up
budget_lines = 7525
reason = "Split from agent_runs along the sprawl-audit verdict split (ADR 0002); budget at its measured size, source plus tests (decision 39), plus 15%, as scope-budget sets a split module."
owns = "The stop rules and the owner's settings for them: counting a session's progress, repeated gate failures and time, and deciding whether a hook call continues, pauses or ends the run."
capabilities = []
consumers = ["agent_runs.cli", "agent_runs.hook"]

[[module]]
name = "agent_runs.units"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/units.py", "marketplace/plugins/agent-runs/scripts/agent_runs/ledger.py", "marketplace/plugins/agent-runs/scripts/agent_runs/modules.py", "marketplace/plugins/agent-runs/scripts/agent_runs/claims.py", "marketplace/plugins/agent-runs/scripts/agent_runs/integration.py", "marketplace/plugins/agent-runs/scripts/agent_runs/collide.py"]
tests = ["marketplace/plugins/agent-runs/tests/test_units.py", "marketplace/plugins/agent-runs/tests/test_claims.py", "marketplace/plugins/agent-runs/tests/test_modules.py"]
# split from agent_runs by the agent_runs redesign (ADR 0002); budget is the measured size plus 15%, rounded up
budget_lines = 4151
reason = "Split from agent_runs along the sprawl-audit verdict split (ADR 0002); budget at its measured size, source plus tests (decision 39), plus 15%, as scope-budget sets a split module."
owns = "A parallel run's units and the owner's approval of its plan, the ledger, claims with leases and the scope they grant, the integration branch, conflict detection, and which sprawl module a path belongs to."
capabilities = []
consumers = ["agent_runs.cli", "agent_runs.hook", "agent_runs.workers"]

[[module]]
name = "agent_runs.workers"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/spawn.py", "marketplace/plugins/agent-runs/scripts/agent_runs/integrate.py", "marketplace/plugins/agent-runs/scripts/agent_runs/fleet.py"]
tests = ["marketplace/plugins/agent-runs/tests/test_spawn.py", "marketplace/plugins/agent-runs/tests/test_integrate.py", "marketplace/plugins/agent-runs/tests/test_fleet.py"]
# split from agent_runs by the agent_runs redesign (ADR 0002); budget is the measured size plus 15%, rounded up
budget_lines = 4303
reason = "Split from agent_runs along the sprawl-audit verdict split (ADR 0002); budget at its measured size, source plus tests (decision 39), plus 15%, as scope-budget sets a split module."
owns = "Starting a worker session for each unit, merging done units through the integrator's queue, and watching and winding down a parallel run."
capabilities = ["subprocess"]
consumers = ["agent_runs.cli", "agent_runs.hook"]

[[module]]
name = "agent_runs.hook"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/hook.py", "marketplace/plugins/agent-runs/scripts/agent_runs/hosts.py", "marketplace/plugins/agent-runs/scripts/agent_runs/scope_gate.py", "marketplace/plugins/agent-runs/scripts/agent_runs/gates.py", "marketplace/plugins/agent-runs/scripts/agent_runs/notify.py"]
tests = ["marketplace/plugins/agent-runs/tests/test_hook.py", "marketplace/plugins/agent-runs/tests/test_hosts.py", "marketplace/plugins/agent-runs/tests/test_review_fixes.py", "marketplace/plugins/agent-runs/tests/fixtures/**"]
# split from agent_runs by the agent_runs redesign (ADR 0002); budget is the measured size plus 15%, rounded up
budget_lines = 6405
reason = "Split from agent_runs along the sprawl-audit verdict split (ADR 0002); budget at its measured size, source plus tests (decision 39), plus 15%, as scope-budget sets a split module."
owns = "Answering each host's hook call: turning Claude, Codex and Grok hook JSON into events, recognising gate commands, applying the stop rules and the parallel-run gates, telling the owner, and replying to the host."
capabilities = ["subprocess"]
consumers = []

[[module]]
name = "agent_runs.cli"
paths = ["marketplace/plugins/agent-runs/scripts/agent_runs/cli.py", "marketplace/plugins/agent-runs/scripts/agent_runs/cli_parallel.py", "marketplace/plugins/agent-runs/scripts/agent_runs/cli_io.py"]
tests = ["marketplace/plugins/agent-runs/tests/test_cli.py"]
# split from agent_runs by the agent_runs redesign (ADR 0002); budget is the measured size plus 15%, rounded up
budget_lines = 1363
reason = "Split from agent_runs along the sprawl-audit verdict split (ADR 0002); budget at its measured size, source plus tests (decision 39), plus 15%, as scope-budget sets a split module."
owns = "The agent-runs command line: declaring, inspecting, resuming and ending runs, and the commands for parallel runs."
capabilities = ["subprocess"]
consumers = []
```

The same step edits `sprawl.base`'s `consumers`: `agent_runs` becomes `agent_runs.units`. That is the module holding `modules.py`, which loads `sprawl.config` and `sprawl.lines`. `agent-runs-hooks` keeps its charter and `test_hook_files.py`.

## Every agent_runs file and where it goes

### Source files

The counts are non-blank lines, as sprawl counts them. `scripts/agent-runs`, the 11-line launcher, has no `.py` suffix, so sprawl's source globs never measured it. It stays outside every module's `paths`.

| File | Source lines | Module |
|---|---|---|
| `jsontypes.py` | 20 | `agent_runs.tools` |
| `commands.py` | 41 | `agent_runs.tools` |
| `gitrun.py` | 73 | `agent_runs.tools` |
| `__init__.py` | 2 | `agent_runs.base` |
| `declare.py` | 189 | `agent_runs.base` |
| `runs.py` | 562 | `agent_runs.base` |
| `paths.py` | 22 | `agent_runs.base` |
| `adopt.py` | 211 | `agent_runs.base` |
| `decide.py` | 460 | `agent_runs.rules` |
| `signature.py` | 46 | `agent_runs.rules` |
| `config.py` | 124 | `agent_runs.rules` |
| `progress.py` | 268 | `agent_runs.rules` |
| `units.py` | 784 | `agent_runs.units` |
| `ledger.py` | 64 | `agent_runs.units` |
| `modules.py` | 175 | `agent_runs.units` |
| `claims.py` | 486 | `agent_runs.units` |
| `integration.py` | 154 | `agent_runs.units` |
| `collide.py` | 115 | `agent_runs.units` |
| `spawn.py` | 533 | `agent_runs.workers` |
| `integrate.py` | 598 | `agent_runs.workers` |
| `fleet.py` | 383 | `agent_runs.workers` |
| `hook.py` | 723 | `agent_runs.hook` |
| `hosts.py` | 754 | `agent_runs.hook` |
| `scope_gate.py` | 689 | `agent_runs.hook` |
| `gates.py` | 67 | `agent_runs.hook` |
| `notify.py` | 65 | `agent_runs.hook` |
| `cli.py` | 388 | `agent_runs.cli` |
| `cli_parallel.py` | 486 | `agent_runs.cli` |
| `cli_io.py` | 9 | `agent_runs.cli` |

### Test files

| File or glob | Lines | Module |
|---|---|---|
| `test_declare.py` | 107 | `agent_runs.base` |
| `test_runs.py` | 298 | `agent_runs.base` |
| `test_adopt.py` | 212 | `agent_runs.base` |
| `conftest.py` | 7 | `agent_runs.base` |
| `test_agent_runs_pytest_timeout.py` | 13 | `agent_runs.base` |
| `test_config.py` | 45 | `agent_runs.rules` |
| `test_decide.py` | 753 | `agent_runs.rules` |
| `test_signature.py` | 60 | `agent_runs.rules` |
| `fixtures/codex-31h.json` | 1,369 | `agent_runs.rules` |
| `fixtures/overnight-2026-11-22.json` | 674 | `agent_runs.rules` |
| `fixtures/sdd-307.json` | 2,744 | `agent_runs.rules` |
| `test_units.py` | 719 | `agent_runs.units` |
| `test_claims.py` | 1,003 | `agent_runs.units` |
| `test_modules.py` | 109 | `agent_runs.units` |
| `test_spawn.py` | 840 | `agent_runs.workers` |
| `test_integrate.py` | 840 | `agent_runs.workers` |
| `test_fleet.py` | 547 | `agent_runs.workers` |
| `test_hook.py` | 701 | `agent_runs.hook` |
| `test_hosts.py` | 858 | `agent_runs.hook` |
| `test_review_fixes.py` | 387 | `agent_runs.hook` |
| `fixtures/**` |  | `agent_runs.hook` |
| `test_cli.py` | 302 | `agent_runs.cli` |

`fixtures/**` in `agent_runs.hook` covers the 51 host-payload fixtures. In the simulation, the `tests` module and `unassigned` both measured 0, so no file was left out.

## Allowed imports between modules

| Module | May import |
|---|---|
| `agent_runs.tools` | nothing in agent_runs |
| `agent_runs.base` | nothing in agent_runs |
| `agent_runs.rules` | `agent_runs.base`, `agent_runs.tools` |
| `agent_runs.units` | `agent_runs.base`, `agent_runs.tools`; `modules.py` also loads `sprawl.config` and `sprawl.lines` from the sprawl plugin at run time |
| `agent_runs.workers` | `agent_runs.base`, `agent_runs.tools`, `agent_runs.units` |
| `agent_runs.cli` | every module except `agent_runs.hook` |
| `agent_runs.hook` | every module except `agent_runs.cli` |

Before the split, all of these imports were inside one module, so no rule applied. The 47 imports that exist today already follow this table. There is no cycle between the seven modules, and no import has to be removed.

## What callers rely on, and what keeps working

No file moves, so every import path stays `agent_runs.<file>`. The owner's `agent-runs` command, the hook scripts under `hooks/` that call `agent_runs.hook.main`, and the tests all keep working unchanged. Only `sprawl.toml`, `.sprawl/`, `pyproject.toml` and the `Makefile` change.

## Global Constraints

- Change no Python file. If a step seems to need one, stop and report it.
- Each module's limit is its measured size plus 15%, rounded up. Measure again before step 1, and recompute if any file has changed since 9b3a89d.
- Add no `[[exception]]` beyond the crossings `sprawl exceptions --propose` prints on the charter-only tree. Add them only after checking that each one is in the list below.
- No commit edits `.sprawl/` until `sprawl update` has run. `sprawl accept exceptions` runs only after that update, as in the sprawl core's split.
- Run tests and sprawl with temporary files under `/mnt/scratch`.

## Move order

### Crossing imports become dated exceptions

Once step 1's charters are in place, sprawl reports each import between two of the new modules as a new `edges` failure. There are 47, the count the simulation found. `sprawl exceptions --propose --reason '...'` prints each as an `[[exception]]` entry, with the date step 1 lands and the reason "imported inside the old agent_runs module; crosses a module line since the agent_runs split":

```text
agent_runs.cli -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/declare.py
agent_runs.cli -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/paths.py
agent_runs.cli -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/runs.py
agent_runs.cli -> agent_runs.rules : marketplace/plugins/agent-runs/scripts/agent_runs/decide.py
agent_runs.cli -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/commands.py
agent_runs.cli -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/jsontypes.py
agent_runs.cli -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/claims.py
agent_runs.cli -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/ledger.py
agent_runs.cli -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/units.py
agent_runs.cli -> agent_runs.workers : marketplace/plugins/agent-runs/scripts/agent_runs/fleet.py
agent_runs.cli -> agent_runs.workers : marketplace/plugins/agent-runs/scripts/agent_runs/integrate.py
agent_runs.cli -> agent_runs.workers : marketplace/plugins/agent-runs/scripts/agent_runs/spawn.py
agent_runs.hook -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/adopt.py
agent_runs.hook -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/declare.py
agent_runs.hook -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/paths.py
agent_runs.hook -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/runs.py
agent_runs.hook -> agent_runs.rules : marketplace/plugins/agent-runs/scripts/agent_runs/config.py
agent_runs.hook -> agent_runs.rules : marketplace/plugins/agent-runs/scripts/agent_runs/decide.py
agent_runs.hook -> agent_runs.rules : marketplace/plugins/agent-runs/scripts/agent_runs/progress.py
agent_runs.hook -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/gitrun.py
agent_runs.hook -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/claims.py
agent_runs.hook -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/collide.py
agent_runs.hook -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/integration.py
agent_runs.hook -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/ledger.py
agent_runs.hook -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/modules.py
agent_runs.hook -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/units.py
agent_runs.hook -> agent_runs.workers : marketplace/plugins/agent-runs/scripts/agent_runs/fleet.py
agent_runs.hook -> agent_runs.workers : marketplace/plugins/agent-runs/scripts/agent_runs/integrate.py
agent_runs.rules -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/declare.py
agent_runs.rules -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/paths.py
agent_runs.rules -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/runs.py
agent_runs.rules -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/gitrun.py
agent_runs.units -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/paths.py
agent_runs.units -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/runs.py
agent_runs.units -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/commands.py
agent_runs.units -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/gitrun.py
agent_runs.units -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/jsontypes.py
agent_runs.workers -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/declare.py
agent_runs.workers -> agent_runs.base : marketplace/plugins/agent-runs/scripts/agent_runs/runs.py
agent_runs.workers -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/commands.py
agent_runs.workers -> agent_runs.tools : marketplace/plugins/agent-runs/scripts/agent_runs/jsontypes.py
agent_runs.workers -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/claims.py
agent_runs.workers -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/collide.py
agent_runs.workers -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/integration.py
agent_runs.workers -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/ledger.py
agent_runs.workers -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/modules.py
agent_runs.workers -> agent_runs.units : marketplace/plugins/agent-runs/scripts/agent_runs/units.py
```

Every one of these follows the allowed-imports table, and step 2's contract permits it, so no code step removes them. They end when component 12's charter keys, `may_import` and `layer`, land (agentic-building `docs/superpowers/plans/2026-11-24-boundary-rules.md`). A later plan then writes these edges into each charter's `may_import` and deletes the 47 entries. Until then the count can only fall. Question 4 offers the alternative of accepting them into the `edges` baseline now.

### Steps 1 to 3 in order

1. **Charters and exceptions, in one commit.**
   1. Replace the `agent_runs` entry with the seven charters above.
   2. Change `agent_runs` to `agent_runs.units` in `sprawl.base`'s `consumers`.
   3. Run `sprawl exceptions --propose --reason 'imported inside the old agent_runs module; crosses a module line since the agent_runs split'`. Check its 47 entries against the list above, and append them.
   4. Run `sprawl check --full --no-update`. It must fail only with 47 `exceptions` findings.
   5. Run `sprawl update`. Then the owner, or an agent the owner names, runs `sprawl accept exceptions --reason '...'`.
   6. Run `sprawl check --full --no-update` again. It must exit 0 with no finding for any `agent_runs` module.
   7. Commit `sprawl.toml` and `.sprawl/` together.
2. **The import contract, in one commit.**
   1. In `pyproject.toml`, change `root_package = "sprawl"` to `root_packages = ["sprawl", "agent_runs"]`, and add the five contracts below.
   2. In the `Makefile`, add `marketplace/plugins/agent-runs/scripts` to the `import-contract` target's `PYTHONPATH`.
   3. Run `make import-contract`. It must report 6 contracts kept and 0 broken.
3. **The finish check.** Run the checks in [When the split is finished](#when-the-split-is-finished), and record the results in this plan.

### When the split is finished

- The `agent_runs` charter and its `ceiling_signoff` are gone from `sprawl.toml`.
- No file is in two modules. Each source file that `git ls-files` lists under `marketplace/plugins/agent-runs/scripts/agent_runs/` matches the `paths` of exactly one module.
- Each dated exception is removed, or a later plan holds the step that removes it. For all 47, that is the `may_import` plan named above.
- `sprawl check --full --no-update` reports no new finding for the seven modules, `refactor-due` included, and no `module-ceiling` finding for any of them.
- `make import-contract` keeps all six contracts.

## Import contract

The seven modules are seven stacked layers, from `hook` at the top to `tools` at the bottom. import-linter will not let one layer mix files that may import each other with files that may not. So four `forbidden` contracts keep apart the pairs a straight stack would allow to touch: the hook and the command line, workers and rules, rules and units, and base and tools. Together they enforce the allowed-imports table exactly.

```toml
# The agent_runs import contract (agent_runs redesign, ADR 0002). Seven modules in one stack, from the top;
# the forbidden contracts keep the pairs the allowed-imports table separates from importing each other.
[[tool.importlinter.contracts]]
name = "agent_runs modules import only downward (agent_runs redesign, ADR 0002)"
type = "layers"
containers = ["agent_runs"]
layers = [
    # agent_runs.hook
    "hook : hosts : scope_gate : gates : notify",
    # agent_runs.cli
    "cli : cli_parallel : cli_io",
    # agent_runs.workers
    "spawn : integrate : fleet",
    # agent_runs.rules
    "decide : signature : config : progress",
    # agent_runs.units
    "units : ledger : modules : claims : integration : collide",
    # agent_runs.base
    "declare : runs : paths : adopt",
    # agent_runs.tools
    "jsontypes : commands : gitrun",
]

[[tool.importlinter.contracts]]
name = "agent_runs.hook does not import agent_runs.cli"
type = "forbidden"
source_modules = ["agent_runs.hook", "agent_runs.hosts", "agent_runs.scope_gate", "agent_runs.gates", "agent_runs.notify"]
forbidden_modules = ["agent_runs.cli", "agent_runs.cli_parallel", "agent_runs.cli_io"]

[[tool.importlinter.contracts]]
name = "agent_runs.workers does not import agent_runs.rules"
type = "forbidden"
source_modules = ["agent_runs.spawn", "agent_runs.integrate", "agent_runs.fleet"]
forbidden_modules = ["agent_runs.decide", "agent_runs.signature", "agent_runs.config", "agent_runs.progress"]

[[tool.importlinter.contracts]]
name = "agent_runs.rules does not import agent_runs.units"
type = "forbidden"
source_modules = ["agent_runs.decide", "agent_runs.signature", "agent_runs.config", "agent_runs.progress"]
forbidden_modules = ["agent_runs.units", "agent_runs.ledger", "agent_runs.modules", "agent_runs.claims", "agent_runs.integration", "agent_runs.collide"]

[[tool.importlinter.contracts]]
name = "agent_runs.base does not import agent_runs.tools"
type = "forbidden"
source_modules = ["agent_runs.declare", "agent_runs.runs", "agent_runs.paths", "agent_runs.adopt"]
forbidden_modules = ["agent_runs.jsontypes", "agent_runs.commands", "agent_runs.gitrun"]
```

On a clone of 9b3a89d with these contracts and the sprawl core's existing one, `lint-imports --no-cache` analysed 147 files and 631 dependencies. It kept all six contracts, and the five new ones ignore no import.

## How this was checked before proposing

Everything above was simulated on scratch clones of 9b3a89d, never on this branch:

- **Sizes.** With the seven charters, `measure --json` gave the sizes in the table, with 0 lines in `tests` and `unassigned`.
- **Before the accept.** With full charters and the 47 proposed exceptions, `check --full` failed only on the 47 `exceptions` findings.
- **After the accept.** After `sprawl update` and `sprawl accept exceptions`, `check --full --no-update` exited 0, with no finding for any `agent_runs` module.

## Options considered and rejected

The decision record lists the options and why each lost: [0002](../adr/0002-split-agent-runs-into-seven-modules.md#considered-options).

## Questions for the owner

1. Do you approve the seven modules and their proposed `owns` sentences?
2. Do you approve the seven limits at measured size plus 15%? They add 2,838 lines of room over the old limit of 22,931, which had 527 lines left.
3. `agent_runs.tools` is 134 lines in three files. It exists to keep `base` under the cluster rule's 5-file threshold. Keep it, or fold it into `base` and accept a permanent cluster score of 2 there?
4. The 47 crossings all follow the allowed-imports table. Keep them as dated exceptions until component 12's `may_import` replaces them, or accept each into the `edges` baseline now with `sprawl accept edges <identity> --reason '...'`?
5. Do you approve widening the import contract to two root packages, so `make gate` checks agent_runs too?

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
|---|---|---|---|---|
| New modules or packages | 3 | 0 | 0 | |
| New external services or daemons | 0 | 0 | 0 | |
| New protocols or wire formats | 0 | 0 | 0 | |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines, estimated | unset | 0 | 0 | |

Split along an audit verdict, not counted: `agent_runs` into `agent_runs.tools`, `agent_runs.base`, `agent_runs.rules`, `agent_runs.units`, `agent_runs.workers`, `agent_runs.hook` and `agent_runs.cli`: sprawl-audit verdict `split` ([The audit verdict for agent_runs is split](#the-audit-verdict-for-agent_runs-is-split))

The lines row counts code, and the plan writes none. It does add about 330 lines of configuration: seven charters, 47 exceptions and five import contracts.

The cheapest workable option is to renew the ceiling sign-off. It fails decision 54, which gave the sign-off 30 days for this redesign.

## Library search

not needed: the plan writes no code, only sprawl charters, exceptions and import contracts
