---
name: start-project-run
description: Use when the owner asks to start a bounded run or kick off work on a project, routing through its standing division leader (ovr:<short>) while spawning workers in agent-runs:<repo>.
---

# Start a project run through its division leader

Start a bounded run for a repository and hand it to the repo's standing division leader in `ovr:<short>` (reusing any live division leader, or starting one if none is running), while ephemeral workers spawn into per-repo `agent-runs:<repo>` workspaces.

Use the installed `agent-runs` command on `PATH`. Default host/model unless the owner specifies another: **`agy` (`gemini-4-neon-high`)**.

## Pick the entry path

1. **The project already has a `plan.md` with `## Units`:**
   From the project's checkout directory, run:
   ```sh
   agent-runs start <length> --title "<short title>" "<concise description>" --plan <plan.md> --spawn-route --kind agy --tick
   ```
   `--spawn-route` resolves the repo to its configured division (`[divisions.*]` in `~/.config/agent-runs/config.toml`, falling back to standalone `ovr:<repo>`), reuses the live `ovr-<short>` leader if present, or starts it in `ovr:<short>` without binding it to a single `AGENT_RUNS_RUN_ID`.

2. **The project has an intake backlog (no `plan.md` yet):**
   Read the `run-intake-backlog` skill, emit a `plan.md` with `## Run policy` and `## Units`, then run the `start ... --spawn-route --tick` command above.

3. **Standing division work without a time-bound run:**
   If the task is ongoing or exploratory rather than a time-bound batch, ensure the division leader directly with `agent-runs oversee <division-or-short> --focus` instead of declaring an artificial deadline.

## After launch

- Report the **division (`ovr:<short>`), project, run title, and concise description** (with the internal `r-...` ID in parentheses), and what the initial `tick` spawned in `agent-runs:<repo>`.
- Tell the owner if `agent-runs-tick.timer` is not yet active on this machine.
- Remind the owner of the interaction model: **direct decisions surface in `ovr:<short>`, open briefs roll up deterministically into `garden/latest.md` for general `oversee`, and you can pull directly into worker panes in `agent-runs:<repo>` anytime.**
