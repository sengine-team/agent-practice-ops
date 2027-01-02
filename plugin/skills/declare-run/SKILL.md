---
name: declare-run
description: Use when the owner asks the current interactive session to continue working unattended, overnight, for a stated duration, or until a clock time via one agent-ops start call. Do not use to route project work through a division leader (use start-project-run), split a multi-worker plan with ## Units (use orchestrate-run), or handle an already-paused run (use agent-ops).
---

# Declare an unattended run

Turn the owner's words into exactly one `agent-ops start` call, then tell the owner what it
printed. A declared run may go on while the owner is away. It pauses only when it stops making
progress.

## Run one command, and nothing before it

Use the installed `agent-ops` command on `PATH`. From a checkout or a shell without the
command on `PATH`, use the absolute path to `scripts/agent-ops` in the plugin root, two
folders above this skill's folder.

Make the `start` call your first agent-ops call. Do not run `--help`, `status` or `list`
first. This skill already gives the whole syntax:

```text
agent-ops start <length> ["<goal>"] [--title "<short title>"] [--description "<text>"] [agents=N] [stuck=60m] [per_item=N] [--plan <plan.md> [--tick]]
```

When starting a parallel run from an existing plan file with a `## Units` table, pass `--plan <plan.md> --tick` to declare the run, bind this session to `route`, load the plan, and dispatch the initial batch in one command.

The length is one argument. Quote it when it has a space, such as `"till 11pm"`.

| The owner says | The call |
| --- | --- |
| "leave it going tonight while I sleep" | `agent-ops start overnight` |
| "go till 11pm on the migration" | `agent-ops start "till 11pm" "the migration"` |
| "5 hours on the refactor" | `agent-ops start 5h "the refactor"` |
| "work for 90 minutes, at most 20 agents" | `agent-ops start 90m agents=20` |
| "until 18:30" | `agent-ops start "until 18:30"` |

- **Length.** Use `<n>h` or `<n>m` for a span, `"till <time>"` or `"until <time>"` for a clock
  time, and `overnight` for "overnight" or "tonight" (until 07:00). Keep the owner's am or pm.
  For an hour without one, write the one they mean: "till 6" said in the afternoon is
  `"till 6pm"`.
- **Goal.** Take it only from the owner's own words, such as "the migration". When the owner
  named no goal, leave it out. Never write one from the plan, the repo or the conversation.
- **Title.** Pass `--title "<short title>"` when the owner gives a long description and a shorter label helps; otherwise a clean short title is auto-derived from the goal or project.
- **Limits.** Add `agents=`, `stuck=` or `per_item=` only when the owner set that limit. Never
  add a budget the owner did not ask for. The defaults are already set.

## Tell the owner the first line it prints

The first output line describes the run with its title ahead of the ID, for example:

```text
Run "the migration" (r-20261123-1500-3f9a): until 23:00 (8h), up to 480 agents, pauses after 45 min without progress.
```

Repeat that line to the owner word for word, then carry on with the work. The second line,
`Bound when this session's next tool call runs.`, needs no action. If the command exits 2, it
names the problem and gives an example. Fix the length and run it once more.

## Ask only when no time is given

- **No time at all**, such as "keep working on this while I'm away": ask one question, "How long,
  or until when?", and declare after the answer.
- **No request to work unattended**, such as "go ahead", "carry on" or "do it": declare
  nothing. Do the work.
- **A `/loop` or a Codex goal with no time**: declare nothing. The hooks adopt it as a 12-hour
  run on their own.

## If the run pauses later

Follow the agent-ops skill: write the report it names, then stop.
