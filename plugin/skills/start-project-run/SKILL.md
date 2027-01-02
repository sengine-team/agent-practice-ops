---
name: start-project-run
description: Use when the owner asks to kick off project work or start a bounded run routed through its standing division leader (<short>:ovr) with workers in <short>:ao. Do not use to bind only the current session for unattended work (use declare-run), operate as the standing General Staff or division desk (use oversee), or orchestrate unit merges directly (use orchestrate-run).
---

# Start a project run through its division leader

Route project work through its standing division leader in `<short>:ovr`. Reuse the live leader or start one if needed. Workers run in the division's `<short>:ao` workspace.

Use the installed `agent-ops` command on `PATH`. The default `agy` worker model comes from `~/.config/agent-ops/config.toml` (configured lightweight tier).

## Pick the entry path

1. **Ordinary project work:** Queue it with `agent-ops handoff add <division-or-short> "<short title>" "<concise instructions>" --repo <repo>` and run `agent-ops handoff deliver`. Use `agent-ops oversee <division-or-short> --focus` to open the receiving desk. The division lead picks up ready work continuously.

2. **The owner requested a time box and the project has a `plan.md` with `## Units`:**
   From the project's checkout directory, run:
   ```sh
   agent-ops start <length> --title "<short title>" "<concise description>" --plan <plan.md> --spawn-route --kind agy --tick
   ```
   `--spawn-route` resolves the repo to its configured division (`[divisions.*]` in `~/.config/agent-ops/config.toml`, falling back to standalone `<repo>:ovr`), reuses the live `ovr-<short>` leader if present, or starts it in `<short>:ovr` (recognizing legacy `ovr:<short>` during migration) without binding it to a single `AGENT_RUNS_RUN_ID`.

3. **The owner requested a time box and the project has an intake backlog:**
   Read the `run-intake-backlog` skill, emit a `plan.md` with `## Run policy` and `## Units`, then run the `start ... --spawn-route --tick` command above.

## After launch

- Report the division, project, and work queued. Include the handoff or run ID if the owner asks for it. For a time-boxed batch, report what the initial `tick` spawned and tell the owner if `agent-ops-tick.timer` is inactive.
- Remind the owner of the interaction model: **direct decisions surface in `<short>:ovr` (and once confirmed there, execute locally without double-confirmation in `oversee`), open briefs roll up deterministically into `garden/latest.md` for general `oversee`, and you can pull directly into worker panes in `<short>:ao` anytime.**
- Send follow-ups and wakes with `agent-ops message`. Never type a raw `herdr agent prompt`. Never send unsolicited WalkyTalky to `oversee`. Never set `TimerCondition: any` alongside background tasks.
