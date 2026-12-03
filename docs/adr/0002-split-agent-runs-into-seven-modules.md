---
status: accepted
date: 2026-12-02
last_verified: 2026-12-02
---
# Split agent_runs into seven modules chartered by explicit file lists

## Context and problem

The `agent_runs` module in `sprawl.toml` is too big, and this record proposes splitting it. It covers all of agent-runs' Python under `scripts/**` and holds 8,491 source lines in 29 files. That is over the 4,000-line ceiling of decision 52. It passes only under the owner's ceiling sign-off, which expires on 2026-12-24 (decision 54). sprawl-audit gives it the verdict `split`, from `module-surface agent_runs::cli 20` on an emptied baseline.

The owner has not decided. This record and [the agent_runs redesign plan](../plans/2026-11-25-agent-runs-redesign.md) are the charter change proposal. The plan holds the evidence, the file map, the charters and the steps.

## Considered options

- Seven modules chartered by explicit file lists, with no file moved: `agent_runs.tools`, `agent_runs.base`, `agent_runs.rules`, `agent_runs.units`, `agent_runs.workers`, `agent_runs.hook` and `agent_runs.cli`, from 134 to 2,298 source lines each. Chosen.
- The same split as six modules, with the three helper files in `base` and `gates.py`, `notify.py` and `adopt.py` in `rules`: rejected. A simulation of step 1 made `base` and `rules` `refactor-due`. Each scored 2 for loose file clusters and 1 for co-change pairs that become new once they cross a module line.
- Four modules, with units and workers as one parallel-runs module: rejected, because that module would hold 3,292 source lines, over the 2,500-line soft target.
- Move the files into subpackages now: rejected for now. It rewrites imports and patch targets across 29 source files and 18 test files, with no `sprawl move` command to do it.
- Extract parallel runs into a plugin of its own: rejected. Both halves share run records and the one hook entry point, so the hook would import across plugins.
- Renew the ceiling sign-off past 2026-12-24: rejected, because decision 54 gave it 30 days for exactly this redesign.

## Decision outcome

The owner approved all five questions in the plan on 2026-12-02. Split `agent_runs` into the seven modules. Each module's limit is its measured size, source plus tests (decision 39), plus 15% rounded up, as scope-budget sets a split module's limit.

Two things changed between the proposal and the approval, and the split follows the newer state:

- `sprawl_api.py` was added after the proposal. It goes in `agent_runs.units` beside `modules.py`, its only importer, so `units` gains the `subprocess` capability. The limits were measured again on 2026-12-02: the seven total 26,045 lines, 3,114 more than the old limit of 22,931.
- The bundled sprawl core, its import-linter contract and the `sprawl.toml` file left agent-plugins in commit `2a28f42`. The standalone Agent Practice Sprawl supports the `may_import` charter key, so each module lists what it may import. The 47 crossing imports are accepted into the `edges` baseline instead of becoming dated `[[exception]]` entries, and `[sections.boundary]` fails on any import a charter does not allow.

## Consequences

- No code moves, so no caller changes. The `agent-runs` command and the hook entry point stay where they are.
- The new limits total 25,769 lines, 2,838 more than the old limit of 22,931, all visible in `sprawl.toml`.
- The ceiling sign-off goes away with the old charter. Every new module is under 2,500 source lines.
- The 47 dated exceptions stay until component 12's `may_import` charter key lands. A later plan then moves them into the charters and deletes the entries. No code step removes them, because each is an allowed import.
- `agent_runs.tools` is a 134-line module. It exists so that no module of 5 or more files holds groups of files that do not import each other, which sprawl's cluster signal would score permanently.
