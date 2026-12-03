---
name: orchestrate-run
description: Use when the owner asks to split work across parallel agents, sessions, worktrees or workspaces, or to speed up a plan with more workers.
---

# Split a plan across parallel workers

Run one plan with several worker sessions, one worktree each, and merge their branches into one
integration branch. The number of workers follows the plan's units, not the number the owner
names. "Split this across 6 agents" with 3 independent modules means 3 workers.

Use the installed `agent-runs` command on `PATH`. From a checkout or a shell without the
command on `PATH`, use the absolute path to `scripts/agent-runs` in the plugin root, two
folders above this skill's folder. As orchestrator, never claim a unit or write a unit's files.

## Follow these steps in order

1. **Get a plan with a `## Units` table.** If the plan has none, add one. The columns are
   `id | title | modules | depends_on | skeleton | check`.
   - `id` matches `[a-z0-9][a-z0-9-]*`, and `integration` is reserved. `modules` and
     `depends_on` are comma-separated, and `-` means none.
   - Each module must be a `[[module]]` name in the repo's `agent-practice-sprawl.toml`. A parallel run needs
     `agent-practice-sprawl.toml` with modules: without it every path is in the one module `unassigned`, and
     `units init` refuses any other name.
   - `skeleton` is `yes` or `no`. Mark one unit as the skeleton: the first producer, or the
     smallest unit that runs end to end. `check` is a command in backticks.
2. **Split along module boundaries and the dependency graph.** One unit per module group. A unit
   that needs another's output lists it in `depends_on`. Files every unit touches, such as a
   lockfile or a shared index, go in an `## Integrator paths` bullet list. Only the integrator
   writes them.
3. **Declare the run, then load the units.** Run `agent-runs start 8h "<goal>"`, with the
   length the owner gave, such as `8h` or `90m`. Then run `agent-runs units init <plan.md>`.
   The initial plan is authorized by the owner's request for the run.
4. **Confirm a changed plan.** Run `units init` again only after the plan changed. Show the
   owner the revised units table and wait for the owner to reply `approve`. Do not confirm it
   yourself. Until then, no unit from the revised plan can be claimed.
5. **Run the skeleton unit alone, then merge it.** Run `agent-runs spawn <skeleton id>` and
   wait until `agent-runs status` shows it done. Then run `agent-runs integrate` (step 7) and
   wait until status shows the skeleton `merged`. Other eligible units open immediately after
   that merge. A unit that depends on another still waits until that one is merged, since its
   branch starts from the integration branch.
6. **Spawn the rest.** Run `agent-runs spawn <unit>` for each unit, with `--kind claude|codex|grok`
   when the owner names an agent. Start at most 4 workers, the run's limit. Start no more than
   there are units that can be claimed now: `todo` units in `agent-runs status` that wait for
   nothing. A refused spawn says why, so do not retry it. Each worker gets the unit's brief as
   its first prompt. If spawn says the brief was not sent, send it with the command it prints. If spawn says a pane waits on a startup prompt, the owner
   must answer it; then run `agent-runs spawn <unit> --resume`, never a second spawn.
7. **Run the integrator.** In this session, run `agent-runs integrate` when units are done, and
   again as more finish. It merges done units, producers first, and blocks a unit that leaves
   its modules, conflicts or fails a check. Add `--continue` to go on past a blocked unit. A
   session that held a claim cannot be the integrator.
   - Each merge runs the checks, which can take many minutes. Run `integrate` in the
     background, or with your shell's longest timeout, and read the result from
     `agent-runs status`. If the shell kills it mid-merge, the next `integrate` backs that merge
     out and merges the unit again.
   - A blocked unit comes back with `agent-runs units unblock <unit>`, after its worker fixed
     the branch. Its worker is told why on its next call. A new `agent-runs spawn <unit>` reuses
     the unit's worktree and branch once no live claim holds them.
8. **Report what merged.** Run `agent-runs status` and give the owner the merged units, the
   blocked units with their reasons, any collisions, and the integration branch
   `run/<id>/integration`. Say what is left.

## Keep to these limits

- Never give two workers the same module. Two units that share a module run one after the other:
  make the second depend on the first.
- Never run more workers than there are units that can be claimed.
- Read-only scouts and reviewers may run on top of the worker limit. They write nothing.
- Use best-of-N, 2 to 4 attempts at one unit, only when the owner asks for it.

## To stop early

Run `agent-runs drain <id>`. Each worker's next tool call is told to commit its work as WIP,
run `agent-runs release` and stop. After the grace period, 600 s unless you pass `--grace`, run
`agent-runs drain --report <id>`. It lists the sessions still holding claims and messages each
one and prints collie's receipt (add `--wake` to type it into a resting session). It never closes a pane: it prints the `herdr pane close` command, and the owner decides.
