---
kind: reference
status: active
created: 2026-11-23
last_verified: 2026-12-07
---

# Pause agent runs that stop making progress

Agent Runs groups agent work into runs. A run has a deadline, an agent cap and stuck rules.
When a run stops making progress, its hooks pause it: they deny its tool calls, ask the agent to
write a short report, and notify the owner. Nothing is killed. The owner resumes the run with a
prompt or with `agent-runs resume <id>`.

The plugin is a standard-library Python package, one hook entry file for Claude, Codex and Grok,
the `agent-runs` command and three skills. Every rule starts in observe mode.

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
| `scripts/agent_runs/cli.py` | The subcommands: `start`, `status`, `resume`, `end`, `list`, `events`, and for parallel runs `units`, `consult`, `tick`, `claim`, `release`, `need`, `spawn`, `integrate`, `integrator reset` and `drain`. |
| `scripts/agent_runs/tiers.py` | Execution-mode verbs (`route`, `plan`, `consult`, `research`, `intake`, `build`, `review`), tier names (`T1`–`T3`), and `TierTarget` parsing. |
| `scripts/agent_runs/declare.py` | The short declaration form, such as `8h` or `till 6am`, the run record and its one-line description. |
| `scripts/agent_runs/runs.py` | Run and session records under locks, binding a session to a run, and the event log. |
| `scripts/agent_runs/adopt.py` | Markers that adopt a run already under way: overnight contracts, Codex goals, loops and `.coord` status files. |
| `scripts/agent_runs/progress.py` | What counts as progress: new code commits and new lines in progress files. |
| `scripts/agent_runs/decide.py` | The stuck rules, judged on each hook call. |
| `scripts/agent_runs/gates.py`, `signature.py` | Which shell commands are gate runs, and the signature of a gate failure. |
| `scripts/agent_runs/config.py`, `permissions.py` | The owner's config file: which rules pause, `[tiers]` targets, and `[permissions]` role policies. |
| `scripts/agent_runs/hosts.py` | Reads each host's hook payload and writes each host's reply. |
| `scripts/agent_runs/hook.py` | One hook call: bind, observe, decide, reply. |
| `scripts/agent_runs/scope_gate.py`, `mode_gate.py` | The gates of a run with units: drain, plan approval, claims, scope, session-bound execution-mode restrictions, and bounded `route` Stop checks. |
| `scripts/agent_runs/jsontypes.py` | Narrows decoded JSON without casts. |
| `scripts/agent_runs/notify.py` | Runs the run's notify command on a pause, on wrap-up and when the deadline ends the run. |
| `scripts/agent_runs/units.py`, `run_policy.py` | The plan's `## Units` table, `## Run policy` parser, `units.json`, approval, consult rulings, and done records. |
| `scripts/agent_runs/claims.py`, `gitrun.py`, `modules.py` | Unit claims with a 20-minute lease, the scope gate's git calls and module lookup. |
| `scripts/agent_runs/ledger.py` | The run's ledger of claims, spawns, merges, blocks and collisions. |
| `scripts/agent_runs/spawn.py`, `integration.py` | Starts a worker in herdr; makes the integration branch. |
| `scripts/agent_runs/integrate.py`, `collide.py` | The merge queue, and collision checks between live branches. |
| `scripts/agent_runs/dispatch.py`, `dispatch_batch.py`, `dispatch_wake.py` | Deterministic T0 dispatcher (`agent-runs tick`), slot accounting, and delivery-verified wakes. |
| `scripts/agent_runs/fleet.py` | The one-screen status of a run with units, `drain` and the drain report. |
| `scripts/agent_runs/summary.py`, `summary_format.py`, `summary_units.py`, `titles.py` | Human-readable run titles, concise descriptions, blockers, progress, and `--json` views for `list`, `status`, and `oversee-runs`. |
| `scripts/agent_runs/herdr_launch.py`, `host_perms.py`, `route_spawn.py` | Shared Herdr agent startup, role-scoped host permission flags, route session spawning, and verified folder-trust prompt confirmation. |
| `scripts/agent_runs/divisions.py`, `briefs.py` | Division config (`[divisions.*]`), prefix/remote repo resolution, parent hierarchy, short Herdr labels (`ovr:<short>`), and atomic per-division briefs. |
| `scripts/agent_runs/oversee.py`, `oversee_herdr.py` | Standing General Staff (`oversee` at Herdr #1) and division leader (`ovr:<short>`) Herdr workspace manager. |
| `scripts/agent_runs/garden.py` | Read-only trace, division briefs, Sprawl, docs, and nightly-review digest (`agent-runs garden [--division NAME]`) writing per-division and general (`garden/latest.md`) reports. |
| `systemd/agent-runs-tick.service`, `.timer` | Optional `systemd --user` timer that runs `agent-runs tick --wake` periodically. |
| `systemd/agent-garden.service`, `.timer` | Optional morning-prep `systemd --user` timer (`05:15` daily) that runs `agent-runs garden --since 24h --notify --wake`. |
| `systemd/agent-oversee-startup.service` | Optional login `systemd --user` service that waits for Herdr and starts `oversee-runs` at position #1 after a reboot. |
| `hooks/common/hook.py` | The thin entry file every host runs, with the event name as its argument. |
| `hooks/hooks.json` | Claude hooks. |
| `hooks/codex/hooks.json` | Codex plugin hooks. `managed_block.toml` is the same set for `~/.codex/config.toml`. Use one or the other, never both. |
| `hooks/grok/agent-runs-gate.json` | Grok hooks, installed by `hooks/grok/install_grok_hooks.sh`. |
| `skills/declare-run/SKILL.md` | Turns the owner's words into one `agent-runs start` call. |
| `skills/start-project-run/SKILL.md` | Starts a project run from any chat session and spawns a dedicated `route` session in `agent-runs:<project>` (`agy-neon` default). |
| `skills/oversee-runs/SKILL.md` | Single cross-project oversight session above all per-project `route` sessions (`agy-neon` default), plus fast-path single-task dispatch and alert intake. |
| `skills/garden-guardrails/SKILL.md` | Reads run traces, stalls, and review findings and turns recurring agent failures into Layer 1–3 deterministic guardrails instead of longer prose. |
| `skills/prune-agent-prose/SKILL.md` | Audits `AGENTS.md`, skills, and docs to replace enforceable prose with code/lints/tests and prove remaining text earns its context window via blinded A/B/C ablation evals. |
| `skills/triage-alerts/SKILL.md` | Maps `garden-digest` and systemd/notification failures to their owning repos, dispatches read-only `investigate` workers, and compiles a Morning Brief in `oversee-runs`. |
| `skills/agent-runs/SKILL.md` | What to do when a run pauses or drains, and how to read status and events. |
| `skills/orchestrate-run/SKILL.md` | Splits a plan across parallel workers: units, approval, skeleton first, spawn, integrate, report. |

## Run the command

After installation, run `agent-runs` from `PATH`. From a checkout, run `plugin/scripts/agent-runs`.

## Install Agent Practice Sprawl for named units

Named-module runs require the standalone `agent-practice-sprawl` 0.2.0 console command on `PATH`.
Install it by following the [Agent Practice Sprawl installation guide](https://github.com/sengine-team/agent-practice-sprawl#install-and-run-agent-practice-sprawl).
Agent Runs asks that command's own Python environment to validate and read modules, so it does not
use a bundled Sprawl plugin. Repositories without a config may use only the `unassigned` module.

`agent-practice-sprawl.toml` is the current config name. Agent Runs still reads `sprawl.toml` and
`growth.toml` to preserve a legacy plan's scope, but a full `agent-practice-sprawl check` on either
old name asks the repository owner to rename it before checking.

| Command | What it does |
| --- | --- |
| `agent-runs start <length> [goal] [--title TEXT] [--description TEXT] [key=value]` | Declares a run with an explicit or auto-derived short title, prints its description (title ahead of ID), then `Bound when this session's next tool call runs.` |
| `agent-runs status [id] [--json]` | Shows one run, or every live run, with title, description, project, time remaining, progress, and blockers (`--json` for structured output). |
| `agent-runs resume <id>` | For the owner. Resumes a paused run, or a paused undeclared session by its session id. |
| `agent-runs end <id>` | Ends a run. Its sessions leave it on the owner's next prompt. |
| `agent-runs list [--json]` | Lists every run, newest first, with project, title ahead of ID, status, timing, progress, blockers, and concise description (`--json` for structured output). |
| `agent-runs events [--since 2h]` | Prints the event log after a cutoff, a length or an ISO time. |
| `agent-runs oversee [division] [--kind KIND] [--cwd DIR] [--focus] [--top-only]` | Starts or restarts standing General Staff (`oversee`, pinned to top) or a standing division leader (`ovr:<short>`). |
| `agent-runs divisions [--json]` | Lists configured divisions (hierarchy, short acronyms, matched repos, open briefs, and live status). |
| `agent-runs brief add\|list\|resolve` | Files, lists, or resolves deterministic division briefs rolled up into `garden/latest.md`. |
| `agent-runs garden [--since 24h] [--division NAME] [--repos DIR ...] [--output PATH] [--notify] [--wake]` | Runs a read-only trace, division briefs, Sprawl, docs, ledger, Herdr, ad-hoc shell, systemd, and nightly-review digest, writing `garden/divisions/<name>.md` and `garden/latest.md`. |

These commands serve a run with units, and the orchestrate-run skill uses them:

| Command | What it does |
| --- | --- |
| `agent-runs units init <plan.md>` | Reads the plan's `## Units` table into `units.json`. The owner's request to run the plan authorizes the initial units. A changed plan needs an owner reply of `approve`. |
| `agent-runs units check` / `restore` | Lists changes since approval / rewrites `units.json` from the approved copy. |
| `agent-runs units done <unit>` | From the unit's claimed worktree, runs its approved check and marks the unit done if it passes. |
| `agent-runs units block <unit> --reason TEXT` | Marks a unit `blocked` and records the blocking session so consult blocks cannot be silently cleared by another worker. |
| `agent-runs units unblock <unit>` | Puts a unit the integrator blocked back to todo. A new spawn reuses its worktree and branch. |
| `agent-runs consult record <unit> --verdict approve\|block` | Records a `plan_sha`-bound consult ruling that satisfies (or blocks) high-irreversibility or policy-added unit spawns. |
| `agent-runs tick [id] [--dry-run] [--wake]` | Runs one deterministic T0 dispatch pass under `tick.lock`: integrates done writable units, spawns ready units up to the worker cap, and wakes on consult-needed or liveness-idle with open backlog. |
| `agent-runs claim [unit]` / `release` / `need <text>` | A worker claims a unit, gives it up, or notes what it needs from outside. |
| `agent-runs spawn <unit> [--kind claude\|codex\|grok\|agy] [--resume]` | Makes the unit's worktree, starts a worker in the project's dedicated `agent-runs:<project>` herdr workspace (tagged via `herdr` metadata), and sends it the unit's brief. If the host agent waits on a startup prompt (folder trust, hooks review), the owner answers it and `--resume` then sends the brief without making anything new. |
| `agent-runs integrate [--continue] [--check CMD]` | Merges done units into `run/<id>/integration` and blocks a unit that leaves its modules, conflicts or fails a check. |
| `agent-runs integrator reset <run>` | For the owner. Clears the run's integrator session. |
| `agent-runs drain <run> [--grace S]` | Sets the run to draining. Each worker's next call is told to commit WIP, release and stop. Claims and spawns are refused. The grace period is 600 s by default. |
| `agent-runs drain --report <run> [--wake]` | After the grace period, lists sessions still holding claims and sends each a WalkyTalky message through `collie`, then shows collie's receipt; a message left in a resting session's inbox is typed only with `--wake`. It closes no pane. It prints `herdr pane close <pane>` for the owner. |

`agent-runs status <id>` for such a run shows each unit's state (todo, claimed, done, blocked
or merged), the claims with their age, collisions, merges, the agent budget used and the last
progress.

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

Follow the [repository installation instructions](../README.md#install-for-one-host). Observe mode logs `would-pause` events. A rule pauses runs when the owner sets it to enforce.

| Host | Hook file | Timeouts |
| --- | --- | --- |
| Claude | `hooks/hooks.json`: SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure and Stop | 5 s for tool events, 10 s for the rest |
| Codex | `hooks/codex/hooks.json`: SessionStart, UserPromptSubmit, PreToolUse, PostToolUse and Stop | the same |
| Grok | `hooks/grok/agent-runs-gate.json`: the Claude events without PostToolUseFailure, plus SubagentStart | the same |
| Antigravity (`agy`) | `hooks.json`: SessionStart, PreInvocation, PreToolUse, PostToolUse and Stop | the same |

Claude sends a failed shell call only as PostToolUseFailure, so Claude registers it. A Grok
subagent has its own session id, so Grok registers SubagentStart to link it to its parent. Every
tool event uses the matcher `*`. After installing, trust the hooks with `/hooks` in Codex, and
start a new Grok session or run `/hooks reload`.

The Grok installer is maintained in `hooks/grok/install_grok_hooks.sh`.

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

[tiers]
T1 = ["claude:--model haiku"]
T2-light = ["claude:--model sonnet"]
T2-build = ["claude:--model opus", "grok"]
T3 = ["codex:--model gpt-6.2-astra"]

[permissions]
default = "bypass"              # prompt | accept-edits | auto | bypass
oversee = "bypass"
route = "bypass"
build = "bypass"
high_irreversibility = "bypass" # optional stricter cap for units with irreversibility >= 3
allow_commands = []             # optional extra allowed prefixes when using auto/accept-edits
deny_commands = []              # optional extra hard-denied command prefixes
```

`[permissions]` defaults to `bypass` paired with hard deny rules (`agy --dangerously-skip-permissions --settings '{"permissions":{"deny":[...]}}'`, `claude --dangerously-skip-permissions --disallowedTools ...`, `grok --always-approve --deny ...`, `codex --yolo`) plus matching `PreToolUse` enforcement in `mode_gate.py` across all four hosts. Routine repo scripts, local-network ops, verification, and ordinary branch `git push` run without modal prompts while release/publish/tag/force-push actions (`gh release`, `git tag`, `git push --tags`, `git push --force`, `npm/cargo/uv publish`, `sudo`, `pkexec`, `rm -rf /`, `rm -rf ~`, secret files) and `scope_gate`/`mode_gate` boundaries stay hard-denied. Stricter `auto`, `accept-edits`, or `prompt` modes remain available per role via `[permissions]` or `--permissions`; explicit permission flags in `[tiers]` always take precedence.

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
| `events.jsonl` | One JSON line per event: `declare`, `adopt`, `pause`, `would-pause`, `resume`, `wrap-up`, `end` (also when the deadline ends a run), `hook-error` and more. |
| `adhoc/<repo>-<hash>.jsonl` | Passive `PreToolUse` log of ad-hoc shell calls (`http-call`, `remote-op`, `repo-script`, `inline-script`, `service-op`) per repository, redacted and summarized by `agent-runs garden --since <window>`. |
| `pending/`, `newcomers/`, `children/` | Binding notes for new sessions and Grok subagents. |
| `markers.json` | Which run each adopted marker became, so a marker whose run ended is not adopted again. |

Every file and folder is written readable by other users (0644 and 0755).
The hook deletes session, pending, child and newcomer files untouched for 7 days.
