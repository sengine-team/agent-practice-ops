---
kind: feature
status: active
date: 2026-12-16
last_verified: 2026-12-16
actors: [human, llm]
surfaces: [cli]
---

# Run an allowlisted recipe without a worker pane

`agent-ops recipe` runs a command the lead already authorized. The allowlist is the authorization. The runner does not grant install or publish. A tick runs at most one queued recipe after it integrates finished dispatches, and it does not open a pane. Exit 0 files an info brief and does not wake the desk. A nonzero exit, a dirty tree, a commit mismatch, or a timeout queues a build dispatch with the log attached. That handoff is success, so the command exits 0.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-16
- **Read when:** queueing `just test-install`, `just install`, `just ci`, `just check`, or a fast-forward push, or asking why the tick ran a recipe with no worker pane.
- **Search terms:** recipe, recipe queue, recipe run, allowlist, gate pass, sha-drift, dirty-tree, nonzero-exit, timeout.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.recipe-queue` | Queue one allowlisted command against a pinned commit. | human, llm | cli |
| `feat.recipe-list` | List queued and finished recipes, or print the queue as JSON. | human, llm | cli |
| `feat.recipe-run` | Run every queued recipe, or one recipe by id. | human, llm | cli |
| `feat.recipe-tick` | Run at most one due recipe after dispatch integration. | llm | cli |

## How to get to it

Queue and run are orchestrator commands. They exit 1 for a dispatched worker, for an owner chat session, and for a set mode other than `route` or `oversee`. `recipe list` stays readable. A bad argument exits 2.

The queue is `recipes.json` in the Agent Ops state directory, `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops`. Each log is `recipe-logs/<id>.log` in that same directory. A missing queue file is empty. Bad JSON raises and is not rewritten.

## Driving it

1. Queue a recipe. The repo path and the commit id are required. The division is one nonempty line. The timeout is seconds. The default is 5400 (90 minutes). The minimum is 1. The maximum is 21600 (6 hours). A boolean or a non-finite timeout is rejected. One leading `--` is stripped from the command.

```bash
agent-ops recipe queue \
  --repo /mnt/work/projects/agent-practice-ops \
  --sha <40-or-64-hex-commit> \
  --division agent-practice \
  -- just ci
```

2. List the queue with `agent-ops recipe list`. An empty queue prints `No recipes.` Pass `--json` for the stored records.
3. Run the queue with `agent-ops recipe run`. It drains every due recipe, one after another, and continues after an independent failure. `agent-ops recipe run --id <id>` runs that id. An empty queue prints `No queued recipes.` A missing id prints `No recipes.`
4. Leave the tick to run one recipe. `agent-ops tick-dispatches` integrates finished dispatches first, then claims at most one queued recipe. An idle tick prints nothing about recipes.

The allowlist is exactly `just test-install`, `just install`, `just ci`, `just check`, or `git push <remote> <branch>`. The commit id is 40 or 64 hex digits and is not all zeros. The repo path is absolute. A push is rewritten to a non-forced update of `refs/heads/<branch>` at that commit, with `--no-follow-tags`, `--recurse-submodules=no`, and that remote's mirror set to false.

Before the command runs, the runner reads `HEAD` and `git status --porcelain=v1 --untracked-files=all`. The commit compare ignores case and surrounding space. Any nonempty status, including untracked files, is a dirty tree. An empty `HEAD` is a commit mismatch. If `git status` fails and `HEAD` still matches, the tree is treated as dirty.

Exit 0 prints `passed <id> <brief-id> gate: pass <command>` and files an info brief whose summary starts `Exit 0 at <sha>.` The brief does not notify. A failure prints `escalated <id> <dispatch-id> <reason>`. The reason is `sha-drift`, `dirty-tree`, `nonzero-exit`, or `timeout`. The queued build task names the repo, the expected commit, the original command, the log path, and the last 40 log lines, capped at 4000 characters. A second escalation for the same recipe reuses the dispatch named `recipe-<id>`. A recipe still marked running after its timeout is killed, then escalates as `timeout`, and is not started again.

## Gotchas

Queueing a recipe does not authorize a new install or a new publish. The lead authorizes the command by queueing one of the five allowlisted forms. The tick never opens a worker pane. A long `just ci` does not drain the rest of the recipe queue, because the tick runs one recipe. `recipe run` does drain the queue. A checkout refusal is written to the log and does not run the command. A missing repo fails the HEAD check and escalates as `sha-drift` without starting the command. If the command cannot be started after a clean checkout, the runner records the error, treats the status as 127, and escalates as `nonzero-exit`. A command that exceeds its timeout is killed and escalates as `timeout`.

## Verification

- Rule tests live in `plugin/tests/recipe_runner/test_recipe_runner_core.py`.
- Queue, tick, checkout, and process tests live in `plugin/tests/recipe_runner/test_recipe_exec.py`.
