---
name: agent-ops
description: Use when an active run pauses, winds down on a drain, or hits a deadline, when asked why an agent stopped, or to inspect, pause, drain, or hold running work. Do not use to declare a new unattended run (use declare-run), route project work through a division leader (use start-project-run), orchestrate a parallel unit plan (use orchestrate-run), or act as General Staff or a division leader (use oversee).
---

# Agent runs: pauses, reports and why a run stopped

agent-ops groups agent work into runs. A run that stops making progress is paused: its tool
calls are denied, it writes a short report, and the owner gets a notification. Nothing is
killed. The owner resumes it.

## A pause means write the report, then stop

A paused run's tool calls are denied with a message like this:

```text
Run r-20261123-2210-3f9a paused: No progress for 45 minutes. Write what you finished, what is left, and what you need to /home/me/.local/state/agent-ops/runs/r-20261123-2210-3f9a/report.md, then stop. The owner resumes it.
```

1. Write the report to the path in the message. It needs three short parts: what you finished,
   what is left, and what you need from the owner. Reading files and writing that one report
   are still allowed.
2. Stop. End your turn with one line that says the run paused and where the report is.

Never work around a pause. Do not retry the call with another tool, start a subagent or a new
session, edit anything under the agent-ops state folder, unset its variables, or run
`agent-ops resume` yourself. The owner resumes a run by typing a prompt or by running
`agent-ops resume <id>`.

The same goes for the two other messages. "is past its deadline" means the run is wrapping up:
it has 15 minutes to write its report, then it ends. While it wraps up you may still run one
plain `git add ...` or `git commit ...` per call to keep your last work. "has ended" means write the report if you
have not, then stop.

## Find out why an agent stopped

Use the installed `agent-ops` command on `PATH`. From a checkout or a shell without the
command on `PATH`, use the absolute path to `scripts/agent-ops` in the plugin root, two
folders above this skill's folder.

| Command | Shows |
| --- | --- |
| `agent-ops status [id] [--json]` | One run, or every live run: title ahead of ID, description, project/repo, status with time remaining, blockers, pause reason, and report path. A run with units also shows each unit's state, claims, collisions, merges and any drain. `--json` prints structured summaries. |
| `agent-ops list [--json]` | Every run, newest first, including adopted ones: project, title ahead of ID, status, time remaining/deadline, progress, blockers, and concise description. `--json` prints structured summaries. |
| `agent-ops events --since 2h` | The event log after a cutoff, as JSON lines. `--since` also takes an ISO time. |

In the event log, look first at these kinds:

- `pause` gives the run, the reason and the report path.
- `would-pause` means a rule fired in observe mode. It only logged, and nothing paused.
- The owner controls `resume`, `detach`, and ending runs with live bindings, workload, units,
  or consequential effects.
- The owning division lead (`<short>:ovr`) decides routine cleanup of expired Monitor records.
  Before ending an exact run ID, recheck its expired Monitor status, zero live bindings, zero
  workload and units, and confirmed ledger-only effects. Check live panes and sessions, workers,
  services, and active claims as applicable. Missing evidence leaves the record open for review.
  Preserve every explicit hold. Bring a genuine owner choice forward when the action falls outside
  the verified remit. Record the exact IDs, checks, and disposition in a division info brief.
  See the [Oversee skill](../oversee/SKILL.md) for retiring superseded
  owner questions. Owner direction is recorded in `b-20261211-1335-8175`.
- `adopt` means a run was taken up from a marker, such as an overnight contract, a `/loop` or a
  Codex goal. The run's `source` says which.
- `hook-error` means the hook crashed and allowed the call. Report it to the owner.

Every rule starts in observe mode. Only the rules the owner switched to `enforce` in
`~/.config/agent-ops/config.toml` pause anything.

## Commands for a parallel run

A run with units has several worker sessions. The orchestrate-run skill says when to use them.
These commands are for that run:

| Command | Who runs it | What it does |
| --- | --- | --- |
| `agent-ops units init <plan.md>` | route / plan | Reads the plan's `## Units` table into `units.json`. The owner's request authorizes the initial plan; additive units within `## Run policy` auto-approve; other changes require an owner reply of `approve`. |
| `agent-ops units check` | anyone | Lists changes to `units.json` since approval. |
| `agent-ops units done <unit>` | worker | In the worker's claimed worktree, runs the unit's approved check and marks the unit done if it passes. |
| `agent-ops units block <unit> --reason TEXT` | consult / worker | Marks a unit `blocked` with a reason in the ledger (consult blocks require the `consult` session or owner to unblock). |
| `agent-ops units unblock <unit>` | owner / consult / worker | Puts a blocked unit back to `todo` (consult-blocked units may only be unblocked by the bound `consult` session or the owner). |
| `agent-ops units restore` | worker or route | Rewrites `units.json` from the approved copy. |
| `agent-ops consult record <unit> --verdict approve\|block` | consult or owner | Records a `plan_sha`-bound consult ruling for high-irreversibility (`>= 3`) or policy-added units. |
| `agent-ops tick [id] [--dry-run] [--wake]` | T0 timer / route | Runs one deterministic dispatch pass (for `id`, or all active runs when omitted): integrates done writable units, spawns ready units, and wakes on consult-needed or liveness-idle. |
| `agent-ops claim [unit]` | worker | Claims a unit, the first claimable one when none is named. |
| `agent-ops release` | worker | Gives the claim up. |
| `agent-ops need <text>` | worker | Notes in the ledger what the unit needs from outside it. |
| `agent-ops spawn <unit> [--kind claude\|codex\|grok] [--resume]` | route / T0 | Makes the unit's worktree and starts a worker in the division's `<short>:ao` herdr workspace (`<repo>:ao` for standalone repos; `--resume` sends the brief after a startup prompt). |
| `agent-ops integrate [--continue] [--check CMD]` | integrator | Merges done units into `run/<id>/integration`, producers first. |
| `agent-ops integrator reset <run>` | owner | Clears the run's integrator session, from a plain terminal or with `--owner-said`. |
| `agent-ops drain <run> [--grace S]` | owner or orchestrator | Tells every worker to commit WIP, release and stop. |
| `agent-ops drain --report <run>` | owner or orchestrator | After the grace period, lists sessions still holding claims and messages each. |

## When a drain starts, wind down

A draining run denies a worker's tool calls with: "Commit your work as WIP on your branch, run
`agent-ops release`, then stop. Run each as its own command." Do exactly that. You may still read,
write the report, run `git add` and `git commit` in your own worktree, and run `agent-ops release`.
You may chain those with `;`, `&&`, `||` or newlines if nothing else is in the line (no pipes,
redirects or substitutions). After the release,
stop. A draining run accepts no new claim and no new spawn.

## Before unattended work

When the owner asks for work to go on unattended, declare the run first with the declare-run
skill. Otherwise the session counts as undeclared, and its rule pauses it after 120 minutes
with no owner prompt once the owner enforces that rule.

## Stop work by stage

Use the command that matches the stage you need to stop. These commands already exist.

| Stage | Command | What it does |
| --- | --- | --- |
| Admission | `agent-ops dispatch-queue cancel <id>` | Drops one queued dispatch that has not launched. `agent-ops dispatch-queue list` shows the queue. |
| Admission | `agent-ops dispatch-queue drain` | Starts queued dispatches that now fit. It does not cancel the queue. |
| Active workers | `agent-ops pause --below high\|normal\|low` | Drains unit runs, and pauses other runs, divisions, and local dispatches, strictly below that priority at a safe checkpoint. Add `--dry-run` to preview and `--status` to show active preemptions. Resume with `agent-ops resume --preempted`. |
| Active workers | `agent-ops drain <run>` | Tells workers in that parallel run to commit WIP, release, and stop. |
| Integration | `agent-ops hold add <key> --reason <text> --authority owner\|lead` | Blocks merge of a dispatch id, run id, or branch. Release it with `agent-ops hold release <hold-id>`. If the owner told this interactive session to, add `--owner-said "<their words>"`. |
| Released | `git revert` of the landed commit | Undoes a change that already merged. It does not stop a worker that is still running. |

`agent-ops pipeline <repo> "<task>" --design <repo-relative.md>` drives one build, a cold-read review, and a fast-forward merge. For routine work, use `--scope existing-module-fix` or `--scope docs-only` in place of `--design`. The reviewer receives the original task and the acceptance contract, derives behavior from the diff and the surrounding code before reading the build brief, and defaults to a different model family than the builder. `--review-effort` still applies. `--review-strength` does not, once that family is set. Pass `--review-kind` or `--review-model` to pin the reviewer.

`agent-ops check-worker` audits Sprawl, tests, and install receipts in the worktree before a worker files its completion brief.
