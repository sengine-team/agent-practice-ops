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

The command is `<plugin root>/scripts/agent-runs`. The plugin root is two folders above this
skill's folder.

| Command | Shows |
| --- | --- |
| `agent-runs status [id]` | One run, or every live run: its limits, status, pause reason and report path. |
| `agent-runs list` | Every run, newest first, including adopted ones: id, source, status, deadline. |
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

## Before unattended work

When the owner asks for work to go on unattended, declare the run first with the declare-run
skill. Otherwise the session counts as undeclared, and its rule pauses it after 120 minutes
with no owner prompt once the owner enforces that rule.
