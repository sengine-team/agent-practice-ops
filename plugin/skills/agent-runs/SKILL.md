---
name: agent-runs
description: Use when a run pauses, when asked why an agent stopped, or before unattended work.
---

# Agent runs: pauses, reports and why a run stopped

agent-runs groups agent work into runs. A run that stops making progress is paused: its tool
calls are denied, it writes a short report, and the owner gets a notification. Nothing is
killed. The owner resumes it.

## A pause means write the report, then stop

A paused run's tool calls are denied with a message like this:

```text
Run r-20261123-2210-3f9a paused: No progress for 45 minutes. Write what you finished, what is left, and what you need to /home/me/.local/state/agent-runs/runs/r-20261123-2210-3f9a/report.md, then stop. The owner resumes it.
```

1. Write the report to the path in the message. It needs three short parts: what you finished,
   what is left, and what you need from the owner. Reading files and writing that one report
   are still allowed.
2. Stop. End your turn with one line that says the run paused and where the report is.

Never work around a pause. Do not retry the call with another tool, start a subagent or a new
session, edit anything under the agent-runs state folder, unset its variables, or run
`agent-runs resume` yourself. The owner resumes a run by typing a prompt or by running
`agent-runs resume <id>`.

The same goes for the two other messages. "is past its deadline" means the run is wrapping up:
it has 15 minutes to write its report, then it ends. While it wraps up you may still run one
plain `git add ...` or `git commit ...` per call to keep your last work. "has ended" means write the report if you
have not, then stop.

## Find out why an agent stopped

Use the installed `agent-runs` command on `PATH`. From a checkout or a shell without the
command on `PATH`, use the absolute path to `scripts/agent-runs` in the plugin root, two
folders above this skill's folder.

| Command | Shows |
| --- | --- |
| `agent-runs status [id] [--json]` | One run, or every live run: title ahead of ID, description, project/repo, status with time remaining, blockers, pause reason, and report path. A run with units also shows each unit's state, claims, collisions, merges and any drain. `--json` prints structured summaries. |
| `agent-runs list [--json]` | Every run, newest first, including adopted ones: project, title ahead of ID, status, time remaining/deadline, progress, blockers, and concise description. `--json` prints structured summaries. |
| `agent-runs events --since 2h` | The event log after a cutoff, as JSON lines. `--since` also takes an ISO time. |

In the event log, look first at these kinds:

- `pause` gives the run, the reason and the report path.
- `would-pause` means a rule fired in observe mode. It only logged, and nothing paused.
- `resume`, `end` and `detach` are the owner's actions.
- `adopt` means a run was taken up from a marker, such as an overnight contract, a `/loop` or a
  Codex goal. The run's `source` says which.
- `hook-error` means the hook crashed and allowed the call. Report it to the owner.

Every rule starts in observe mode. Only the rules the owner switched to `enforce` in
`~/.config/agent-runs/config.toml` pause anything.

## Commands for a parallel run

A run with units has several worker sessions. The orchestrate-run skill says when to use them.
These commands are for that run:

| Command | Who runs it | What it does |
| --- | --- | --- |
| `agent-runs units init <plan.md>` | route / plan | Reads the plan's `## Units` table into `units.json`. The owner's request authorizes the initial plan; additive units within `## Run policy` auto-approve; other changes require an owner reply of `approve`. |
| `agent-runs units check` | anyone | Lists changes to `units.json` since approval. |
| `agent-runs units done <unit>` | worker | In the worker's claimed worktree, runs the unit's approved check and marks the unit done if it passes. |
| `agent-runs units block <unit> --reason TEXT` | consult / worker | Marks a unit `blocked` with a reason in the ledger (consult blocks require the `consult` session or owner to unblock). |
| `agent-runs units unblock <unit>` | owner / consult / worker | Puts a blocked unit back to `todo` (consult-blocked units may only be unblocked by the bound `consult` session or the owner). |
| `agent-runs units restore` | worker or route | Rewrites `units.json` from the approved copy. |
| `agent-runs consult record <unit> --verdict approve\|block` | consult or owner | Records a `plan_sha`-bound consult ruling for high-irreversibility (`>= 3`) or policy-added units. |
| `agent-runs tick [id] [--dry-run] [--wake]` | T0 timer / route | Runs one deterministic dispatch pass (for `id`, or all active runs when omitted): integrates done writable units, spawns ready units, and wakes on consult-needed or liveness-idle. |
| `agent-runs claim [unit]` | worker | Claims a unit, the first claimable one when none is named. |
| `agent-runs release` | worker | Gives the claim up. |
| `agent-runs need <text>` | worker | Notes in the ledger what the unit needs from outside it. |
| `agent-runs spawn <unit> [--kind claude\|codex\|grok] [--resume]` | route / T0 | Makes the unit's worktree and starts a worker in the project's `agent-runs:<project>` herdr workspace (`--resume` sends the brief after a startup prompt). |
| `agent-runs integrate [--continue] [--check CMD]` | integrator | Merges done units into `run/<id>/integration`, producers first. |
| `agent-runs integrator reset <run>` | owner | Clears the run's integrator session, from a plain terminal. |
| `agent-runs drain <run> [--grace S]` | owner or orchestrator | Tells every worker to commit WIP, release and stop. |
| `agent-runs drain --report <run>` | owner or orchestrator | After the grace period, lists sessions still holding claims and messages each. |

## When a drain starts, wind down

A draining run denies a worker's tool calls with: "Commit your work as WIP on your branch, run
`agent-runs release`, then stop. Run each as its own command." Do exactly that. You may still read,
write the report, run `git add` and `git commit` in your own worktree, and run `agent-runs release`.
You may chain those with `;`, `&&`, `||` or newlines if nothing else is in the line (no pipes,
redirects or substitutions). After the release,
stop. A draining run accepts no new claim and no new spawn.

## Before unattended work

When the owner asks for work to go on unattended, declare the run first with the declare-run
skill. Otherwise the session counts as undeclared, and its rule pauses it after 120 minutes
with no owner prompt once the owner enforces that rule.
