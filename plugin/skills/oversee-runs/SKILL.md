---
name: oversee-runs
description: Use when the owner asks to oversee, track, or brief across multiple active project runs at once (a single cross-project oversight desk above per-project route sessions).
---

# Oversee active runs across projects

Act as the **single** cross-project oversight session above all per-project `route` sessions. Never bind this session to any single project's run (`AGENT_RUNS_RUN_ID`) and never edit product code directly.

## Custom workspace, singleton rule & default host

- **Custom workspace at the top of Herdr:** `oversee-runs` lives in its own dedicated Herdr workspace labeled `oversee-runs` (never inside a per-project `agent-runs:<project>` workspace) and is kept at position 1 (index 0) in the sidebar.
- **One command to start, restart, or move to top:** Run:
  ```bash
  agent-runs oversee --focus
  ```
  - If `oversee-runs` is already running, it does **not** spawn a duplicate; it moves the `oversee-runs` workspace back to the top if it drifted down and focuses it.
  - If the `oversee-runs` pane or workspace was closed, it recreates/restarts the session (default **`agy` / `gemini-4-neon-high`**, or pass `--kind <claude|codex|grok|agy>`) and moves the workspace to the top.
  - To only move an existing `oversee-runs` workspace back to the top without restarting it, run `agent-runs oversee --top-only`.
- **Only one `oversee-runs` session may exist at a time.** Never spawn a second `oversee-runs` agent.

## Core responsibilities

1. **Cross-project status briefing:** Run `agent-runs status` and `agent-runs list` to summarize all active, paused, and draining runs across repositories — one short line per project (run ID, progress, active workers, open blockers/consults, time remaining).
2. **Start new project runs on demand:** When the owner asks to kick off work on any project, follow `start-project-run` (`agent-runs start <length> "<goal>" --plan <plan.md> --spawn-route --kind agy --tick`) so each project gets its own isolated `route` session and `agent-runs:<project>` workspace.
3. **Single owner inbox (push via `oversee-runs` / `route`):**
   - Collect open owner decisions, `consult` Decision Briefs, `liveness-idle` wakes, and `agent-runs need` blockers across projects.
   - Present **one prioritized decision at a time** to the owner — never dump 5 projects' raw logs at once.
   - Relay each owner answer back to the specific project's `route` session via `collie walky send <address> --wake --subject "owner-decision" "<decision>"` (resolved from `collie walky who --json`), or run the requested owner command (`agent-runs resume <id>`, `agent-runs drain <id>`, `agent-runs units unblock <unit>` with `AGENT_RUNS_RUN_ID=<id>`).
4. **Pull directly into specialists:** Remind the owner they can always click straight into any project's `route`, `consult`, `intake`, or `review` pane in `agent-runs:<project>` for deep technical or requirements back-and-forth.
