---
kind: reference
status: active
created: 2026-11-23
last_verified: 2026-11-23
---

# Pause agent runs that stop making progress

Agent Runs groups agent work into runs. A run has a deadline, an agent cap and stuck rules.
When a run stops making progress, its hooks pause it: they deny its tool calls, ask the agent to
write a short report, and notify the owner. Nothing is killed. The owner resumes the run with a
prompt or with `agent-runs resume <id>`.

The plugin is a standard-library Python package, one hook entry file for Claude, Codex and Grok,
the `agent-runs` command and two skills. Default installs leave it out while the owner reviews
the limits.

## Agent Index

- **Kind:** reference
- **Status:** active
- **Read when:** declaring an unattended run, reading why a run paused, installing the hooks,
  or changing this plugin.
- **Search terms:** agent-runs, run, pause, resume, stuck, no progress, deadline, overnight,
  declare-run, events.jsonl, report.md, observe, enforce, failClosed

| File | What it does |
| --- | --- |
| `scripts/agent-runs` | The command. It puts `scripts/` on the import path and calls `agent_runs.cli.main`. |
| `scripts/agent_runs/cli.py` | The subcommands: `start`, `status`, `resume`, `end`, `list` and `events`. |
| `scripts/agent_runs/declare.py` | The short declaration form, such as `8h` or `till 6am`, the run record and its one-line description. |
| `scripts/agent_runs/runs.py` | Run and session records under locks, binding a session to a run, and the event log. |
| `scripts/agent_runs/adopt.py` | Markers that adopt a run already under way: overnight contracts, Codex goals, loops and `.coord` status files. |
| `scripts/agent_runs/progress.py` | What counts as progress: new code commits and new lines in progress files. |
| `scripts/agent_runs/decide.py` | The stuck rules, judged on each hook call. |
| `scripts/agent_runs/gates.py`, `signature.py` | Which shell commands are gate runs, and the signature of a gate failure. |
| `scripts/agent_runs/config.py` | The owner's config file: which rules pause and which only log. |
| `scripts/agent_runs/hosts.py` | Reads each host's hook payload and writes each host's reply. |
| `scripts/agent_runs/hook.py` | One hook call: bind, observe, decide, reply. |
| `scripts/agent_runs/notify.py` | Runs the run's notify command when it pauses. |
| `hooks/common/hook.py` | The thin entry file every host runs, with the event name as its argument. |
| `hooks/hooks.json` | Claude hooks. |
| `hooks/codex/hooks.json` | Codex plugin hooks. `managed_block.toml` is the same set for `~/.codex/config.toml`. Use one or the other, never both. |
| `hooks/grok/agent-runs-gate.json` | Grok hooks, installed by `hooks/grok/install_grok_hooks.sh`. |
| `skills/declare-run/SKILL.md` | Turns the owner's words into one `agent-runs start` call. |
| `skills/agent-runs/SKILL.md` | What to do when a run pauses, and how to read status and events. |

## Run the command by its absolute path

The command is `<plugin root>/scripts/agent-runs`, and it is not on `PATH`.

| Command | What it does |
| --- | --- |
| `agent-runs start <length> [goal] [key=value]` | Declares a run and prints its description, then `Bound when this session's next tool call runs.` |
| `agent-runs status [id]` | Shows one run, or every run that is running, paused or wrapping up. |
| `agent-runs resume <id>` | For the owner. Resumes a paused run, or a paused undeclared session by its session id. |
| `agent-runs end <id>` | Ends a run. Its sessions leave it on the owner's next prompt. |
| `agent-runs list` | Lists every run, newest first, including adopted runs. |
| `agent-runs events [--since 2h]` | Prints the event log after a cutoff, a length or an ISO time. |

The length is `8h`, `90m`, `"till 6am"`, `"until 18:30"` or `overnight`, which runs until 07:00.
The options are `agents=N`, `stuck=60m` and `per_item=N`. Exit codes are 0 for done, 1 for an
unknown run or a refused change, and 2 for bad arguments.

`start` cannot bind its own session through the environment, because a running session's
environment cannot change. The hook binds that session when its own shell call was
`agent-runs start` itself and the first output line names a run made in the last 60 seconds
that no session has joined. A paused session is never bound or rebound. `start` also leaves a note that lets one new
session in the same folder join within 120 seconds. A session launched with
`AGENT_RUNS_RUN_ID=<id>` exported joins that run, and `AGENT_RUNS_HOURS=<n>` declares a
headless run.

## No hook ever sets failClosed

The hook allows every call it cannot judge. A crash exits 0 and logs `hook-error`. The Grok hook
file never sets `failClosed`, so a broken install never blocks Grok or its subagents. The Codex
plugin check pins the Codex hook file whole, so `failClosed` cannot slip in there either.

## Install

The plugin is in `DEFAULT_PLUGIN_OPT_OUTS` in `scripts/install_marketplace.py`, with the reason
"Pilot: owner reviews limits before default install". A default install leaves it out. Name it
in the installer's `--plugins` list to install it.

```text
/plugin install agent-runs --marketplace <owner>/<repo>
```

| Host | Hook file | Timeouts |
| --- | --- | --- |
| Claude | `hooks/hooks.json`: SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure and Stop | 5 s for tool events, 10 s for the rest |
| Codex | `hooks/codex/hooks.json`: SessionStart, UserPromptSubmit, PreToolUse, PostToolUse and Stop | the same |
| Grok | `hooks/grok/agent-runs-gate.json`: the Claude events without PostToolUseFailure, plus SubagentStart | the same |

Claude sends a failed shell call only as PostToolUseFailure, so Claude registers it. A Grok
subagent has its own session id, so Grok registers SubagentStart to link it to its parent. Every
tool event uses the matcher `*`. After installing, trust the hooks with `/hooks` in Codex, and
start a new Grok session or run `/hooks reload`.

The Grok installer is rendered from `marketplace/shared/hooks/` by `make hooks`. Do not edit it
by hand.

## Config: every rule starts in observe mode

The config file is `$XDG_CONFIG_HOME/agent-runs/config.toml`, which falls back to
`~/.config/agent-runs/config.toml`. A missing file gives the defaults below.

```toml
mode = "observe"            # the default for every rule: "observe" or "enforce"

[rules]
no-progress = "enforce"     # one rule's own mode

[undeclared]
idle_minutes = 120          # pause an undeclared session after this long with no owner prompt
max_agents = 400            # pause an undeclared session at this many subagents
```

In observe mode a rule logs `would-pause` and pauses nothing. In enforce mode it pauses the run.
The rules are `no-progress`, `gate-repeat`, `repeat-call`, `ping-pong`, `no-tool-turns`,
`agents-per-item`, `deadline`, `max-agents`, `gate-rate`, `undeclared-idle`,
`undeclared-agents` and `reread`. `reread` always observes, whatever the file says. A broken
file or value is skipped and logged as `config-error`.

## State layout

State lives in `$XDG_STATE_HOME/agent-runs/`, which falls back to `~/.local/state/agent-runs/`.

| Path | Holds |
| --- | --- |
| `runs/<run id>/run.json` | The run record: limits, status, sessions, repos and counters. |
| `runs/<run id>/report.md` | The report the agent writes when its run pauses or ends. |
| `sessions/<session id>.json` | What the hook remembers about one session between calls. |
| `reports/<session id>.md` | The report of a paused undeclared session. |
| `events.jsonl` | One JSON line per event: `declare`, `adopt`, `pause`, `would-pause`, `resume`, `end`, `hook-error` and more. |
| `pending/`, `newcomers/`, `children/` | Binding notes for new sessions and Grok subagents. |
| `markers.json` | Which run each adopted marker became, so a marker whose run ended is not adopted again. |

Every file and folder is written readable by other users (0644 and 0755).
The hook deletes session, pending, child and newcomer files untouched for 7 days.
