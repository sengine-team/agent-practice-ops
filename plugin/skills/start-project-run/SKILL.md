---
name: start-project-run
description: Use when the owner asks to start a bounded run or kick off work on a project, routing through its standing division leader (<short>:ovr) while spawning workers in <short>:ao.
---

# Start a project run through its division leader

Start a bounded run for a repository and hand it to the repo's standing division leader in `<short>:ovr` (reusing any live division leader, or starting one if none is running), while ephemeral workers spawn into the division's `<short>:ao` workspace.

Use the installed `agent-ops` command on `PATH`. Default host/model unless the owner specifies another: **`agy` (`gemini-4-neon-high`)**.

## Pick the entry path

1. **The project already has a `plan.md` with `## Units`:**
   From the project's checkout directory, run:
   ```sh
   agent-ops start <length> --title "<short title>" "<concise description>" --plan <plan.md> --spawn-route --kind agy --tick
   ```
   `--spawn-route` resolves the repo to its configured division (`[divisions.*]` in `~/.config/agent-ops/config.toml`, falling back to standalone `<repo>:ovr`), reuses the live `ovr-<short>` leader if present, or starts it in `<short>:ovr` (recognizing legacy `ovr:<short>` during migration) without binding it to a single `AGENT_RUNS_RUN_ID`.

2. **The project has an intake backlog (no `plan.md` yet):**
   Read the `run-intake-backlog` skill, emit a `plan.md` with `## Run policy` and `## Units`, then run the `start ... --spawn-route --tick` command above.

3. **Standing division work without a time-bound run:**
   If the task is ongoing or exploratory rather than a time-bound batch, ensure the division leader directly with `agent-ops oversee <division-or-short> --focus` instead of declaring an artificial deadline.

## After launch

- Report the **division (`<short>:ovr`), project, run title, and concise description** (with the internal `r-...` ID in parentheses), and what the initial `tick` spawned in `<short>:ao`.
- Tell the owner if `agent-ops-tick.timer` is not yet active on this machine.
- Remind the owner of the interaction model: **direct decisions surface in `<short>:ovr` (and once confirmed there, execute locally without double-confirmation in `oversee`), open briefs roll up deterministically into `garden/latest.md` for general `oversee`, and you can pull directly into worker panes in `<short>:ao` anytime.**
- Send follow-ups and wakes with `agent-ops message`. Never type a raw `herdr agent prompt`. Never send unsolicited WalkyTalky to `oversee`. Never set `TimerCondition: any` alongside background tasks.
