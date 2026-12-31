---
kind: process
status: active
date: 2026-12-13
last_verified: 2026-12-28
---

# Current State

## Agent Index

- **Kind:** process
- **Status:** active
- **Last verified:** 2026-12-28
- **Read when:** starting work in this repo, to learn what matters now and where the operator docs live.
- **Search terms:** current state, suite integration, bounded context, just ci, tick timer.

## What matters now

The repository maintenance CLI checks configured GitHub repositories and stores findings locally. Its daily timer
requires a separate enable step. [Repository maintenance](../features/repository-maintenance.md) covers setup and
review.

The recipe runner has tested rules for validating allowed commands, checking a clean checkout at the expected commit,
and formatting results. The checkout currently contains only the rules and tests for this runner.

Standing `oversee` and division desks (`<short>:ovr`) are pinned by default to `agy` (`gemini-4-neon-low`), overridable
via `agent-ops oversee --kind` and `--model`.

Owner chat sessions (`agent-ops chat <subject>` or `--from-brief <id>`, with `--kind` and `--model`) open on the bound
division’s desk by default. Unbound chats use the oversee desk. An explicit `--workspace` overrides either default.
Owner chats have a separate role from workers. They can queue and immediately deliver orders via `agent-ops handoff add`
and wake `oversee` via `agent-ops message oversee`, while `agent-ops brief add` prints a no-wake reminder. Read-only
chat sessions may write their own `prompts/handoff-chat-<slug>.md` file.

Idle division leads (`<short>:ovr`) wake via the canonical division inbox and pointer queue on all worker result briefs
(`brief add` with `--run`, including passed gates and `--work history`), `decision`/`blocker` briefs, attention-needing
briefs, stuck dispatch integrations (`conflict`, `failed`, `held` in `tick-dispatches`), and single-run `tick --wake`
passes. Plain non-worker `info` notes without attention markers and merges wake no one. `tick-dispatches`
auto-acknowledges unread notices for quiet merged results (passed gates and `--work history`). Investigate and review
dispatch notices close on their own once their `info` brief is `--work history` with no hold, without a manual resolve.
Legacy `agent:<desk>`
queues are canonicalized to the division inbox.

The dashboard's **Decisions** view lists all qualified pending owner questions. The owner can
answer, close, or defer them in either the web dashboard or terminal UI.
[Decision routing](../features/decision-routing.md) covers the controls and receipts.

Verification batches can be cleared after a verified advance of `master`.
[Batch recovery](../features/build-review-land-pipeline.md#gotchas) gives the conditions and commands.

`agent-ops dispatch-archive DISPATCH_ID --evidence TEXT` archives either an unbound provisional local launch record or
a closed/incomplete remote launch record (non-local `machine`, not `launching`, no worktree record, no active
retirement hold, and remote status `closed` or `agent_kind` empty/`failed`; `active` remote dispatches are refused),
files an `info` brief, and moves the JSON record to `dispatch-archive/`.

`agent-ops clean` closes finished (`done`, `exited`, `stopped`) panes in a live run's unit worktree once the unit is
merged or completed as read-only (clean worktree, no unmerged commits), and closes superseded respawn panes for the same
unit; active, blocked, unmerged, dirty, remote, and integrator worktrees stay held until the run ends or `--force` is
passed. Five minutes after a finished pane's agent exits, `clean` archives a held dirty or unmerged worktree under
`refs/archive/dispatch/`, removes it, notifies the division lead, and kills orphaned process groups ([deterministic
cleanup](../features/deterministic-cleanup.md)).

Division leads with independent expert review execute expert-recommended new modules, structural module splits of any
size (including `<= 2,500` lines), and normal fast-forward git pushes directly without batching. Owner approval is
reserved for creative direction, non-preapproved live host installs, external/production releases, spend, non-carved
destructive actions, external communications, unvetted/paid dependencies, and unreviewed digest-only weakenings.

Offload routing only keeps a dispatch local for a handoff ID (`h-…`) when the task reads or acts on the local handoff
record, not when a handoff ID is merely cited as provenance.

The GitHub `ci` workflow runs only by manual dispatch, at most once a day. `agent-ops auth signin` opens login tabs
directly in `URGENT-agent-login`. The `defect-repeat` stall rule runs in observe mode. The reliable inbox delivery
ledger, `agent_ops.inbox_delivery`, has landed but is not wired in yet.

Local dispatch pre-approves Claude and Codex folder trust for the launch directory.

Local Claude and Codex dispatches scope plugins to a coarse capability profile. `--profile` overrides the profile
derived from `--mode` and the repository fingerprint. `--profile full` leaves the installed catalog unchanged. Grok and
Agy stay unscoped. Claude scoping includes live builtins. Codex scoping includes cache-only remotes. A Codex fallback
re-scopes the host that actually starts. Catalog homes follow the launch environment merged with the process
environment. Claude settings files honor `AGENT_OPS_STATE_DIR`. An unreadable catalog file, or a failed live Claude
plugin list when that merge is required, fails the dispatch.

Managed Herdr tabs and panes match their workspace label (`<workspace label>` when sole or primary, `<workspace
label>-<suffix>` for additional tabs such as `books:ao-workshop-epubcheck` or `books:ovr-int-<slug>`). `agent-ops
relabel` previews renames by default (`--apply` renames in place without closing panes), and `agent-ops oversee --focus`
and `agent-ops layout` apply it.

Division workspace prefixes stay within ten characters as a configuration convention.

Offload hosts live only in `${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml` under `[[offload]]`.

`[offload_policy]` in that same host file sets the `--machine auto` strategy and `default_machine`.

`agent-ops offload list` shows those hosts.

`agent-ops offload status` shows the same list after an SSH probe of reachability and current CPU/RAM use.

`agent-ops offload enable NAME` and `agent-ops offload disable NAME` rewrite `enabled`.

`agent-ops offload cleanup` removes only clean, merged, expired remote workspaces and leftover merged `dispatch/*`
branches.

A warm base clone is the checkout at each host `repo_root`.

`agent-ops offload sync` fast-forwards every enabled host that keeps a warm clone to `origin/master`. Pass a host name
to sync only that host.

Sync refuses a missing clone, a dirty base, a base that is not on `master`, a disabled named host, and a named host with
`keep_warm_repos = false`.

Sync leaves active or dirty worktrees alone.

Dispatch estimates the repository workload before it selects a machine.

`agent-ops dispatch --machine NAME` launches on that named host.

`--machine auto` may choose this machine or an enabled `[[offload]]` host.

`--machine offload` chooses like `auto` but never this machine.

A local or `auto` dispatch launches here only when `MemAvailable` minus the new worker still covers a 2 GiB floor, in
every mode; heavy CI and compile steps wait in the build queue instead of a CI reserve. `auto` spreads admitted work
over this machine and the offload hosts by headroom under each host's own limits, at most 2 placements per host per 180
s, and keeps GPU work over an offload host's `gpu_vram_gb` on this machine. Otherwise it goes to an offload host or
waits in the dispatch queue. Worker count never limits local launches. The tick starts queued dispatches in order, and
`agent-ops dispatch-queue list` and `cancel` manage them. `agent-ops divisions pause|resume NAME...` holds a division:
the tick, `tick-schedule`, handoff delivery, standing-order reminders, queue drain and dispatch return skip it until it
resumes, and `oversee` is never paused ([division pause](../features/division-pause.md)).

Interactive auto dispatch stays on this machine.

A named host is refused when it is unknown, disabled, missing the class, or missing `repo_root` or `herdr_machine`.

A named host is also refused when it is unreachable, over cap, unfit, has an unknown worker count, or is asked for
interactive remote work.

A host at `workspace_max_gb` refuses a new workspace.

When `keep_warm_repos` is true, dispatch requires that warm clone.

When `sync_on_dispatch` is true, dispatch runs `git fetch --prune` on that clone.

When `workspace_root` is set, dispatch then creates `workspace_root/dispatch-<id>` with `git worktree add`.

A read-only launch with empty `workspace_root` uses `repo_root`.

A remote build or release with empty `workspace_root` uses `repo_root/.worktrees/dispatch-<id>`.

Omitting `--machine` uses `default_machine`. That stays local unless the host file sets `auto` and an enabled
`[[offload]]` host exists. An unknown `default_machine` or `strategy` is refused. `--machine local` still forces this
machine.

A remote build does not create a local worktree.

`--dry-run` prints the estimate and chosen machine without launching.

`agent-ops message TARGET --subject WORDS` sends a follow-up or wake. The default `--delivery idle-only` holds a worker
or peer follow-up until the pane is idle with an empty composer, including WalkyTalky pane addresses. When cleanly held
for a resolved busy, focused, not-interactive-ready, or nonempty-composer pane, it prints the hold detail to stdout and
exits `0` while keeping the durable receipt held for retry; unresolved targets and errors still print to stderr and exit
`1`. It also holds when the pane cannot be resolved. `--delivery force` interrupts a working pane, still refuses
WalkyTalky and PTY prompts to `oversee`, and verifies submission. A held force retry does not prompt again until the
composer can be identified. Every send writes a durable receipt. A later failure cannot overwrite `delivered`, and a
later write keeps the later escalation state. `agent-ops message check-stale` retries pending, held, or failed receipts
and escalates a message still undelivered past its timeout. Escalation reloads under the send lock and skips a delivered
receipt before a leader brief or oversee wake. Unreadable receipt files are scan errors. A delivered receipt is not sent
again. An all-runs tick or tick-schedule pass escalates once. A targeted tick reports stale receipts and scan errors
without escalating. Tick still reports those findings when no run is active. A worker reads its held messages mid-turn
with `agent-ops message read`. With `mid_task_notice = true` under `[message]` in the host file, a hook tells a busy
local Claude worker that messages are waiting. The switch is off by default. Worker and peer follow-ups use Collie
WalkyTalky when `collie` is on `PATH`, otherwise an idle-gated Herdr prompt. `oversee` never receives WalkyTalky or a
PTY prompt. `--kind wake` writes a durable inbox receipt, then types one short inbox pointer into the desk only when it
is idle, interactive-ready, unfocused, and its composer is empty. `agent-ops handoff deliver` does the same for division
leaders and retries pointers held for busy desks. Hooked sessions deny raw `herdr agent prompt` and WalkyTalky to
`oversee`.

The operator docs explain three standing facts.

Ops uses Herdr, quota-select, Builds, Sprawl, Docs, and suite-doctor without taking over those tools.

List commands and `agent-ops garden` keep oversee and division-leader context bounded. Garden queues each unpaused
division's fresh findings in its inbox, and a new ready-work check retires the older ones ([bounded leader
context](../features/bounded-leader-context.md)).

Ops does not replace repo-local `just ci`, bypass Sprawl or Docs gates, or enable `agent-ops-tick.timer` without the
owner.

Read [the architecture index](../architecture/README.md) for the durable explanation.

Read [the feature map](../features/README.md) for operator flows.

The repository gate remains `just ci`.

## In flight

The global tick timer stays an owner-enabled user unit. First-time enablement is an owner step after install.

## Related records

- [Plan status decisions](decisions.md)

- [Suite integration](../architecture/suite-integration.md)
- [Bounded leader context](../architecture/bounded-leader-context.md)
- [What Ops does not do](../architecture/ops-non-goals.md)
- [Plugin command reference](../../plugin/README.md)
- [Module, stop-rule, and interaction-boundary diagrams](../diagrams/README.md)
- [Interaction-boundary wake gaps and overlap audit](../plans/2026-12-15-interaction-boundary-wake-gaps.md)
