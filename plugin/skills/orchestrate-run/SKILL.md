---
name: orchestrate-run
description: Use when acting as the orchestrator (route) of an owner-requested time-boxed batch split across parallel worktree workers using a plan.md with ## Units, agent-ops spawn, integrate, and tick. Do not use for routine standing division dispatch (use oversee), single-session unattended declarations (use declare-run), or kicking off a project run via its division lead (use start-project-run).
---

# Split a plan across parallel workers

Run one plan with several worker sessions, one worktree each, and merge their branches into one
integration branch. The number of workers follows the plan's units, not the number the owner
names. "Split this across 6 agents" with 3 independent modules means 3 workers.

For ordinary parallel work, follow the oversee skill and dispatch workers as their tasks become ready.

Use the installed `agent-ops` command on `PATH`. From a checkout or a shell without the
command on `PATH`, use the absolute path to `scripts/agent-ops` in the plugin root, two
folders above this skill's folder. As orchestrator, never claim a unit or write a unit's files.

## Follow these steps in order

1. **Get a plan with a `## Units` table.** If the plan has none, add one. The required columns are
   `id | title | modules | depends_on | skeleton | check`, and optional columns are
   `tier | mode | irreversibility | config_writes`.
   - When a unit needs to edit a protected verification input, list its exact repo-relative
     path in `config_writes`. Separate multiple paths with commas. For the integrator, list
     one exact path per bullet under `## Integrator config writes`. Approval freezes both
     lists. Keep unit files inside their assigned scope.
   - The guard covers build recipes, lint and test configuration, Sprawl inputs and hook
     settings. To protect more files, add repo-relative globs to the top-level `protected`
     array in `agent-ops-guard.toml`, for example `protected = ["scripts/checks/**"]`.
   - `id` matches `[a-z0-9][a-z0-9-]*`, and `integration` is reserved. `modules` and
     `depends_on` are comma-separated, and `-` means none.
   - Each module must be a `[[module]]` name in the repo's `agent-practice-sprawl.toml`. A parallel run needs
     `agent-practice-sprawl.toml` with modules: without it every path is in the one module `unassigned`, and
     `units init` refuses any other name.
   - `skeleton` is `yes` or `no`. Mark one unit as the skeleton: the first producer, or the
     smallest unit that runs end to end. `check` is a command in backticks.
   - `mode` is one of seven verb execution modes: `route | plan | consult | research | intake | build | review`
     (default `build`). Read-only modes (`consult`, `research`, `review`) are blocked from editing
     repository files or running mutating git commands, and do not count against writable worker
     slots. `route` and `plan` may write plans/docs under `docs/` and `.superpowers/`; `intake`
     may write only under backlog/intake paths (`docs/intake/`, `docs/issues/`,
     `docs/requirements/`, `docs/backlog/`, `.superpowers/`). None of them may edit `docs/adr/`,
     product code, or run release/publish/tag/force-push commands (ordinary branch `git push` is allowed on writable/`route` roles; read-only modes still deny `git commit` and `git push`).
   - `tier` is `T1 | T2-light | T2-build | T3` (default `T2-build`; `T0` is the deterministic
     `agent-ops tick` script, not a unit tier). `irreversibility` is `0..5` (`0`–`2` reversible or
     module-local; `3` cross-module/schema/contract, requiring a recorded `consult` approval before
     spawn; `4`–`5` external/destructive, hard stop).
   - Workers spawned in `herdr` are isolated into a dedicated `<short>:ao` workspace
     (`<repo>:ao` for standalone repos) and tagged via `herdr {workspace,pane} report-metadata` (`managed=agent-ops`).
   - For unattended backlog refill, add an optional `## Run policy` section with key-value bullets
     (`allow_proposed_up_to_rev`, `allow_proposed_research`, `max_workers`, `max_t3_consults`,
     `backlog_paths`, `backlog_cmd`, `hard_stops`). Additive units within the policy auto-approve
     without blocking for an owner reply, while writable policy-added units still require a
     recorded `consult` approval before spawning.
2. **Split along module boundaries and the dependency graph.** One unit per module group. A unit
   that needs another's output lists it in `depends_on`. Files every unit touches, such as a
   lockfile or a shared index, go in an `## Integrator paths` bullet list. Only the integrator
   writes them.
3. **Declare the run and load the units.** Run `agent-ops start <length> "<goal>" --plan <plan.md> --tick`
   (with the length the owner gave, such as `8h` or `90m`). That declares the run, binds this
   session to `route`, loads `## Run policy` and `## Units`, and runs the initial `tick --wake`
   pass. (Or run `start`, `mode route`, `units init <plan.md>`, and `tick --wake` separately.)
   The initial plan is authorized by the owner's request for the run.
   - **When the owner is available during a run:** follow **push via `route`, pull into specialists**.
     Workers log blockers via `agent-ops need` and never interrupt the owner directly; `route`
     surfaces one prioritized decision at a time. The owner may drop directly into a `consult`,
     `intake`, or `review` pane in `<short>:ao` (`<repo>:ao` for standalone repos) whenever they want direct back-and-forth,
     and record outcomes via `agent-ops consult record`, the intake graph, or `plan.md`.
4. **Confirm a changed plan.** Run `units init` again only after the plan changed. Show the
   owner the revised units table and wait for the owner to reply `approve`. Do not confirm it
   yourself. Until then, no unit from the revised plan can be claimed.
5. **Run the skeleton unit alone, then merge it.** Run `agent-ops spawn <skeleton id>` and
   wait until `agent-ops status` shows it done. Then run `agent-ops integrate` (step 7) and
   wait until status shows the skeleton `merged`. Other eligible units open immediately after
   that merge. A unit that depends on another still waits until that one is merged, since its
   branch starts from the integration branch.
6. **Spawn the rest.** Run `agent-ops spawn <unit>` for each unit, with `--kind claude|codex|grok`
   when the owner names an agent. Start at most 4 workers, the run's limit. Start no more than
   there are units that can be claimed now: `todo` units in `agent-ops status` that wait for
   nothing. A refused spawn says why, so do not retry it. Each worker gets the unit's brief as
   its first prompt. If spawn says the brief was not sent, send it with the command it prints. If spawn says a pane waits on a startup prompt, the owner
   must answer it; then run `agent-ops spawn <unit> --resume`, never a second spawn.
7. **Run the integrator.** In this session, run `agent-ops integrate` when units are done, and
   again as more finish. It merges done units, producers first, and blocks a unit that leaves
   its modules, conflicts or fails a check. Add `--continue` to go on past a blocked unit. A
   session that held a claim cannot be the integrator.
   - Each merge runs the checks, which can take many minutes. Run `integrate` in the
     background, or with your shell's longest timeout, and read the result from
     `agent-ops status`. If the shell kills it mid-merge, the next `integrate` backs that merge
     out and merges the unit again.
   - A blocked unit comes back with `agent-ops units unblock <unit>`, after its worker fixed
     the branch. Its worker is told why on its next call. A new `agent-ops spawn <unit>` reuses
     the unit's worktree and branch once no live claim holds them.
8. **Report what merged.** Run `agent-ops status` and give the owner the merged units, the
   blocked units with their reasons, any collisions, and the integration branch
   `run/<id>/integration`. Say what is left.

## Keep to these limits

- Send follow-ups and wakes with `agent-ops message`. Never type a raw `herdr agent prompt`. Never send unsolicited WalkyTalky to `oversee`. Never set `TimerCondition: any` alongside background tasks.
- Never give two workers the same module. Two units that share a module run one after the other:
  make the second depend on the first.
- Never run more writable workers than there are units that can be claimed (or `max_workers` in
  `## Run policy`, default 4).
- Read-only `research` and `review` sessions may run on top of the writable worker limit. They
  write nothing and complete without merging. `review` passes check both correctness and
  **parity & ripple** (missing companion updates across docs, skills, UIs/clients, configs,
  installers, and sibling consumers).
- Use best-of-N, 2 to 4 attempts at one unit, only when the owner asks for it.

## Deterministic T0 dispatch (`agent-ops tick`) and escalation

- **T0 dispatch:** Run `agent-ops tick [id] [--dry-run] [--wake]` (or enable the `systemd --user`
  units in `plugin/systemd/agent-ops-tick.{service,timer}`) to integrate `done` writable units,
  fill open worker slots from claimable units, and wake a session only when a `consult` ruling is
  needed or the run is `liveness-idle` with open backlog.
- **Consult and block gates:** Units with `irreversibility >= 3` or writable `policy-added` units
  cannot spawn until a `consult` session records a verdict for the current `plan_sha` with
  `agent-ops consult record <unit> --verdict approve|block [--note "..."]`. A `consult` session
  may also block any unit with `agent-ops units block <unit> --reason "..."`; only that session
  or the owner may unblock it.
- **Tier escalation rubric:** Start routine builds at `T2-build` (`[tiers]` in `config.toml`).
  When a unit stalls twice, spans multiple modules, or carries `irreversibility >= 3`, escalate to
  a bounded `T3` `consult` first (using a Decision Brief), and escalate to a full `T3` `build`
  only if the consult rules it necessary.
- **Decision Brief format (for `consult` escalations):** Keep each brief short and structured:
  1. **Problem:** one-sentence statement of the blocker or design choice.
  2. **Options:** 2–3 concrete paths with tradeoffs.
  3. **Recommendation:** preferred option and why.
  4. **Irreversibility:** level `1..4` and what cannot be undone.
  5. **Verification:** exact command or check that proves the chosen path works.

## To stop early

Run `agent-ops drain <id>` to stop active workers in this run. Queued dispatches, merge holds, and landed commits use the stage table in the [Agent Ops skill](../agent-ops/SKILL.md). A single build that should land only after a cold-read review uses `agent-ops pipeline`.

Each worker's next tool call is told to commit its work as WIP,
run `agent-ops release` and stop. After the grace period, 600 s unless you pass `--grace`, run
`agent-ops drain --report <id>`. It lists the sessions still holding claims and queues their drain notices.
The worker reads its notice with `agent-ops handoff list --division session:<session-id> --inbox`
and acknowledges it with `agent-ops handoff ack ID`. The report prints the pane-close
command for the owner.
