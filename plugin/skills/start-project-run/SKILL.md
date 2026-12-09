---
name: start-project-run
description: Use when the owner asks to start or kick off an unattended or parallel run on a project from any chat session without typing CLI commands, spawning a dedicated project route session in agent-runs:<project>.
---

# Start a project run from any agent

Start a self-contained run for a project and spawn its own dedicated `route` session inside `agent-runs:<project>` in `herdr`, leaving the current chat session free.

Use the installed `agent-runs` command on `PATH`. Default host/model for spawned `route` sessions unless the owner specifies another: **`agy` (`agy-neon`)**.

## Pick the entry path

1. **The project already has a `plan.md` with `## Units`:**
   From the project's checkout directory, run:
   ```sh
   agent-runs start <length> --title "<short title>" "<concise description>" --plan <plan.md> --spawn-route --kind agy --tick
   ```
   Pass `--kind claude|codex|grok|agy` if the owner asked for another host, and `--permissions prompt|accept-edits|auto|bypass` to override `[permissions]` in `~/.config/agent-runs/config.toml` (defaults to `bypass` with hard deny rules for releases/publishes/tags/force-push, `sudo`, `pkexec`, `rm -rf /`, `rm -rf ~`, and secret files, plus `agent-runs` `PreToolUse` scope/mode gates so `route` and workers avoid modal prompt spam while staying guarded). When `--title` is omitted, a clean short title is auto-derived from the goal/repo. Stock folder-trust startup prompts are confirmed automatically during `--spawn-route`.

2. **The project has an intake backlog (no `plan.md` yet):**
   Read the `run-intake-backlog` skill, emit a `plan.md` with `## Run policy` (`backlog_paths`, `allow_proposed_research`, `allow_proposed_up_to_rev`, `max_workers`) and `## Units` (`tier`, `mode`, `irreversibility`), then run the `start --title "<short title>" "<concise description>" --plan <plan.md> --spawn-route --kind agy --tick` command above.

3. **Raw ideas only ("intake for intake"):**
   Either run `collect-requirements` interactively with the owner first, or emit a minimal `plan.md` whose skeleton unit has `mode: intake` (grooming raw notes into `docs/intake/`) and launch it with `--title "<short title>" --spawn-route --tick`.

## After launch

- Report the **project, run title, and concise description** (with the internal `r-...` ID in parentheses), the `agent-runs:<project>` workspace and `route` pane, and what the initial `tick` spawned.
- Tell the owner if the `systemd --user` timer (`agent-runs-tick.timer`) is not yet active on this machine.
- Do not bind the calling chat session to the new project run; the single project `route` session in `agent-runs:<project>` owns the project run (`--spawn-route` automatically reuses any existing live `route` agent in that workspace instead of creating duplicates, and `route` delegates implementation/deploys to workers rather than editing product code itself).
- Remind the owner of the live interaction rule: **push comes through `route` (or `oversee-runs`), pull goes directly into `consult`/`intake`/`review` panes** in `agent-runs:<project>` whenever they want deep back-and-forth.
