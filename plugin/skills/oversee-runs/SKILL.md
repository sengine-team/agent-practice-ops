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
  - Stock folder-trust startup prompts (for example Antigravity CLI's folder-trust dialog in a new directory) are detected and confirmed automatically during `oversee`, `--spawn-route`, and worker spawns; non-trust prompts (such as hooks review or auth) stay open for the owner with a clear pane notice.
  - Host tool permissions follow `[permissions]` in `~/.config/agent-runs/config.toml` (default `bypass` paired with hard deny rules on `agy`/`claude`/`grok` and `PreToolUse` enforcement in `mode_gate.py` across all four hosts so routine repo scripts and local-network calls run without modal prompts while releases/publishes/tags/force-push, `sudo`, `pkexec`, `rm -rf /`, `rm -rf ~`, and secret files stay hard-denied; `auto`, `accept-edits`, and `prompt` remain available via `[permissions]` or `--permissions`). Pass `--permissions <prompt|accept-edits|auto|bypass>` to override one spawn.
  - To only move an existing `oversee-runs` workspace back to the top without restarting it, run `agent-runs oversee --top-only`.
- **Only one `oversee-runs` session may exist at a time.** Never spawn a second `oversee-runs` agent.

## Core responsibilities

1. **Cross-project status briefing (always human-first):** Run `agent-runs status --json` (and `agent-runs list --json` when checking ended/recent runs) to summarize all active, paused, and draining runs across repositories.
   - **Never brief the owner in bare `r-...` IDs.** Lead every item with the **project**, **human-readable run title**, and **concise description**, followed by current state/progress, active workers, open blockers/consults, and time remaining. Keep the internal `r-...` ID tucked in parentheses only when needed for a follow-up CLI action.
2. **Start new project runs on demand (one `route` session per project):** When the owner asks to kick off work on any project, first check `collie walky who --json` and `herdr agent list` for an existing `route` session in `agent-runs:<project>`. Never spawn a second `route` session for a project that already has a live one — message the existing `route` session via WalkyTalky, or run `agent-runs start ... --spawn-route` (which automatically reuses any live `route` agent in `agent-runs:<project>`). Follow `start-project-run` (`agent-runs start <length> --title "<short title>" "<concise description>" --plan <plan.md> --spawn-route --kind agy --tick`) so each project has one isolated `route` coordinator in `agent-runs:<project>`.
3. **Single owner inbox (push via `oversee-runs` / `route`):**
   - Collect open owner decisions, `consult` Decision Briefs, `liveness-idle` wakes, and `agent-runs need` blockers across projects.
   - Present **one prioritized decision at a time** to the owner, naming the project, run title, and concise context — never dump 5 projects' raw logs or bare `r-...` IDs.
   - Relay each owner answer back to the specific project's `route` session via `collie walky send <address> --wake --subject "owner-decision" "<decision>"` (resolved from `collie walky who --json`), or run the requested owner command (`agent-runs resume <id>`, `agent-runs drain <id>`, `agent-runs units unblock <unit>` with `AGENT_RUNS_RUN_ID=<id>`).
4. **Pull directly into specialists:** Remind the owner they can always click straight into any project's `route`, `consult`, `intake`, or `review` pane in `agent-runs:<project>` for deep technical or requirements back-and-forth.
5. **Fast-path single-task dispatch (direct to ship, no `plan.md` ceremony):** When the owner drops a small, well-defined task into `oversee-runs` (typed or via voice-to-text — a bug fix, polish item, query/build optimization, or codebase investigation), skip writing a full `plan.md`. Identify the target repository, open a tab in `agent-runs:<project>`, launch a single scoped worker (`agy` default, or the owner's requested host) briefed with the matching playbook (`bug-fix`, `perf-hillclimb`, `investigate`, or `route-task`), require `just check` + `local-code-review` + runtime proof before completion, and report the verified result back in one concise update.
6. **Alert & failure intake (`triage-alerts`):** When automated alerts or a `garden-digest` wake arrive via WalkyTalky (failed `systemd --user` units, `knowledge-nightly-review` `CHECK`/`REVERT` verdicts, blocked Herdr agents, or Sprawl/CI failures), follow **`triage-alerts`**: map each failure to its owning repository (including `/mnt/work/projects/machine-configuration-omarchy-main` for host-level services), dispatch read-only `investigate` workers in `agent-runs:<project>` (zero edits, zero `pkexec`), and post a numbered **Morning Brief** so the owner can approve fixes with one reply when they wake up.
7. **Overnight `reboot-needed` checkpointing:** When a `reboot-needed` WalkyTalky wake arrives from `update-rollout` while runs or agents are busy, **never kill work mid-edit**. Check `agent-runs status --json` and `herdr agent list`, find the next clean checkpoint (let nearly finished units land, then run `agent-runs drain <id>` on active runs so workers commit WIP and stop cleanly), and leave a short handoff note so the 5-minute quiet-reboot watcher sees a quiet machine and reboots cleanly. After reboot, `agent-oversee-startup.service` restarts `oversee-runs` at position #1.
