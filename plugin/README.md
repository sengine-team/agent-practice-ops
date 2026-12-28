---
kind: reference
status: active
created: 2026-11-23
last_verified: 2026-12-27
---

# Pause agent runs that stop making progress

Agent Ops groups agent work into runs. A run has a deadline, an agent cap and stuck rules.
When a run stops making progress, its hooks pause it: they deny its tool calls, ask the agent to
write a short report, and notify the owner. Nothing is killed. The owner resumes the run with a
prompt or with `agent-ops resume <id>`.

The plugin is a standard-library Python package, one hook entry file for Claude, Codex and Grok,
the `agent-ops` command and three skills. Every rule starts in observe mode.

## Agent Index

- **Kind:** reference
- **Status:** active
- **Read when:** declaring an unattended run, reading why a run paused, installing the hooks,
  or changing this plugin.
- **Search terms:** agent-ops, run, pause, resume, stuck, no progress, deadline, overnight,
  declare-run, events.jsonl, report.md, observe, enforce, failClosed

| File | What it does |
| --- | --- |
| `scripts/agent-ops` | The command. It puts `scripts/` on the import path and calls `agent_ops.cli.main`. |
| `scripts/agent_ops/cli.py` | The subcommands: `start`, `status`, `resume`, `end`, `list`, `events`, `check-worker`, and for parallel runs `units`, `consult`, `tick`, `claim`, `release`, `need`, `spawn`, `integrate`, `integrator reset` and `drain`. |
| `scripts/agent_ops/tiers.py` | Execution-mode verbs (`route`, `plan`, `consult`, `research`, `intake`, `build`, `review`), tier names (`T1`–`T3`), and `TierTarget` parsing. |
| `scripts/agent_ops/declare.py` | The short declaration form, such as `8h` or `till 6am`, the run record and its one-line description. |
| `scripts/agent_ops/runs.py` | Run and session records under locks, binding a session to a run, and the event log. |
| `scripts/agent_ops/adopt.py` | Markers that adopt a run already under way: overnight contracts, Codex goals, loops and `.coord` status files. |
| `scripts/agent_ops/progress.py` | What counts as progress: new code commits and new lines in progress files. |
| `scripts/agent_ops/decide.py` | The stuck rules, judged on each hook call. |
| `scripts/agent_ops/gates.py`, `signature.py` | Which shell commands are gate runs, and the signature of a gate failure. |
| `scripts/agent_ops/config.py`, `permissions.py` | The owner's config file: which rules pause, `[tiers]` targets, and `[permissions]` role policies. |
| `scripts/agent_ops/hosts.py` | Reads each host's hook payload and writes each host's reply. |
| `scripts/agent_ops/hook.py` | One hook call: bind, observe, decide, reply. |
| `scripts/agent_ops/scope_gate.py`, `mode_gate.py` | The gates of a run with units: drain, plan approval, claims, scope, session-bound execution-mode restrictions, and bounded `route` Stop checks. |
| `scripts/agent_ops/jsontypes.py` | Narrows decoded JSON without casts. |
| `scripts/agent_ops/notify.py` | Runs the run's notify command on a pause, on wrap-up and when the deadline ends the run. |
| `scripts/agent_ops/units.py`, `run_policy.py` | The plan's `## Units` table, `## Run policy` parser, `units.json`, approval, consult rulings, and done records. |
| `scripts/agent_ops/claims.py`, `gitrun.py`, `modules.py` | Unit claims with a 20-minute lease, the scope gate's git calls and module lookup. |
| `scripts/agent_ops/ledger.py` | The run's ledger of claims, spawns, merges, blocks and collisions. |
| `scripts/agent_ops/spawn.py`, `integration.py` | Starts a worker in herdr; makes the integration branch. |
| `scripts/agent_ops/integrate.py`, `collide.py` | The merge queue, and collision checks between live branches. |
| `scripts/agent_ops/dispatch.py`, `dispatch_batch.py`, `dispatch_wake.py` | Deterministic T0 dispatcher (`agent-ops tick`), slot accounting, and delivery-verified wakes. |
| `scripts/agent_ops/dispatch_worker.py`, `dispatch_launch.py`, `dispatch_release.py` | One-command worker dispatch (`agent-ops dispatch`) and the tag and push grants of a `--mode release` worker. |
| `scripts/agent_ops/offload.py`, `offload_cli.py`, `offload_parse.py`, `offload_probe.py`, `offload_select.py`, `offload_toggle.py`, `offload_policy.py`, `offload_estimate.py`, `offload_local.py`, `offload_host.py`, `offload_workspace.py`, `offload_cleanup.py`, `offload_sync.py`, `dispatch_offload.py`, `dispatch_scope.py`, `plugin_scope.py`, `plugin_scope_catalog.py`, `plugin_scope_launch.py` | Portable `[[offload]]` hosts from the local host file, `agent-ops offload` list, toggle, cleanup, and sync commands, SSH headroom probes, workload estimates, scheduling policy, warm base clones, remote workspaces, dispatch `--machine` placement, and coarse Claude and Codex plugin profiles. |
| `scripts/agent_ops/message.py`, `message_cli.py`, `message_deliver.py`, `message_idle.py`, `message_walky.py`, `message_guard.py`, `message_shell.py`, `message_receipts.py`, `message_receipt_parse.py`, `message_composer.py`, `message_delivery.py`, `message_stale.py` | `agent-ops message` routing, WalkyTalky send, idle-gated Herdr fallback, idle-only and force delivery, durable receipts, stale-message escalation, oversee inbox receipts, and the PreToolUse deny for raw Herdr prompts and oversee WalkyTalky. |
| `scripts/agent_ops/message_pointer.py` | The idle-desk gate that message routing shares: a desk is safe to type into only when idle or done, unfocused, with an empty visible composer. Also types one owed inbox pointer into such a desk after a wake or `handoff deliver`. It imports nothing from `agent_ops`; `message_delivery.py` supplies the pointer marks, Herdr lookup and prompt sender. |
| `scripts/agent_ops/pipeline.py`, `pipeline_briefs.py`, `pipeline_git.py`, `pipeline_cli.py` | Deterministic `build -> review -> land` pipeline (`agent-ops pipeline`) driving completion-brief waits, commit verification, reviewer dispatch, fast-forward landing, and explicit `--push`. |
| `scripts/agent_ops/isolation.py` | `PreToolUse` isolation for `oversee`, `<short>:ovr`, subagents and dispatched workers. |
| `scripts/agent_ops/release_guard.py`, `release_tags.py`, `release_auth.py`, `release_mode.py` | Release, publish and tag-write checks; read-only `git tag` queries; the release grants in `AGENT_OPS_RELEASE_AUTH`; and the release worker's granted commands. |
| `scripts/agent_ops/fleet.py` | The one-screen status of a run with units, `drain` and the drain report. |
| `scripts/agent_ops/summary.py`, `summary_format.py`, `summary_units.py`, `titles.py` | Human-readable run titles, concise descriptions, blockers, progress, and `--json` views for `list`, `status`, and `oversee`. |
| `scripts/agent_ops/herdr_launch.py`, `host_perms.py`, `route_spawn.py` | Shared Herdr agent startup, role-scoped host permission flags, route session spawning, and verified folder-trust prompt confirmation. |
| `scripts/agent_ops/divisions.py`, `briefs.py` | Division config (`[divisions.*]`), prefix/remote repo resolution, parent hierarchy, short Herdr labels (`<short>:ovr`), and atomic per-division briefs. |
| `scripts/agent_ops/oversee.py`, `oversee_herdr.py` | Standing General Staff (`oversee` at Herdr #1) and division leader (`<short>:ovr`) Herdr workspace manager. |
| `scripts/agent_ops/garden.py` | Read-only trace, division briefs, Sprawl, docs, nightly-review, and token/cache-efficiency digest (`agent-ops garden [--division NAME] [--json]`) writing per-division and general (`garden/latest.md`) reports. |
| `scripts/agent_ops/token_usage.py` | Multi-host (`claude`, `codex`, `grok`, `agy`) transcript token and cache-efficiency telemetry, completion attribution, low-cache-hit outlier detection, and `agent-ops usage` reporting. |
| `scripts/agent_ops/codex_hook_trust.py`, `codex_app_server.py`, `codex_plugin_tree.py`, `codex_local_plugins.py`, `codex_hook_gate.py`, `codex_trust_cli.py` | Trusts an owner-local plugin's own shipped Codex hooks through `codex app-server`, after checking the installed plugin tree against the plugin's source (`agent-ops trust-codex-hooks`), and checks hook trust before a Codex session starts. |
| `scripts/agent_ops/herdr_verify.py`, `codex_fallback.py` | The one verified start every launch uses: reports an agent ready only past its startup screens, and starts the best-ranked of claude, grok and agy with one decision brief when a Codex session's hooks would stop at review. |
| `systemd/agent-ops-tick.service`, `.timer` | Optional user timer that queues run ticks and finished dispatch merges before maintenance. |
| `systemd/agent-ops-tick-run@.service`, `agent-ops-tick-dispatches.service` | Services for individual run ticks and finished build dispatch merges. |
| `systemd/agent-garden.service`, `.timer` | Optional morning-prep `systemd --user` timer (`05:15` daily) that runs `agent-ops garden --since 24h --notify --wake`. |
| `systemd/agent-ops-cleanup.service`, `.timer` | On revisions before the workshop cleanup migration, this opt-in timer runs `agent-ops clean --apply --keep-done` daily at 04:40. During an upgrade, the installer saves and masks the timer for rollback. |
| `systemd/agent-ops-light-clean.service`, `.timer` | On revisions with the workshop cleanup migration, this timer runs `agent-ops host-clean --light --apply` every five minutes. |
| `systemd/agent-ops-deep-clean.service`, `.timer` | On revisions with the workshop cleanup migration, this timer runs `agent-ops clean --apply --host-sessions --keep-done`, then `agent-ops host-clean --apply --no-fetch` every thirty minutes. |
| `systemd/agent-oversee-startup.service` | Optional login `systemd --user` service that waits for Herdr and starts `oversee` at position #1 after a reboot. |
| `hooks/common/hook.py` | The thin entry file every host runs, with the event name as its argument. On Python 3.15 and later it loads each module on first use. |
| `hooks/hooks.json` | Claude hooks. |
| `hooks/codex/hooks.json` | Codex plugin hooks. `managed_block.toml` is the same set for `~/.codex/config.toml`. Use one or the other, never both. |
| `hooks/grok/agent-ops-gate.json` | Grok hooks, installed by `hooks/grok/install_grok_hooks.sh`. |
| `skills/declare-run/SKILL.md` | Turns the owner's words into one `agent-ops start` call. |
| `skills/start-project-run/SKILL.md` | Routes project work to its standing division leader and starts a time-boxed batch when the owner requests one. |
| `skills/oversee/SKILL.md` | Single cross-project oversight session above all per-project `route` sessions (`agy-neon` default), plus fast-path single-task dispatch and alert intake. |
| `skills/garden-guardrails/SKILL.md` | Reads run traces, stalls, and review findings and turns recurring agent failures into Layer 1–3 deterministic guardrails instead of longer prose. |
| `skills/prune-agent-prose/SKILL.md` | Audits `AGENTS.md`, skills, and docs to replace enforceable prose with code/lints/tests and prove remaining text earns its context window via blinded A/B/C ablation evals. |
| `skills/triage-alerts/SKILL.md` | Maps `garden-digest` and systemd/notification failures to their owning repos, dispatches read-only `investigate` workers, and compiles a Morning Brief in `oversee`. |
| `skills/agent-ops/SKILL.md` | What to do when a run pauses or drains, and how to read status and events. |
| `skills/orchestrate-run/SKILL.md` | Splits a requested time-boxed batch across parallel workers and integrates and reports their results. |

## Run the command

After installation, run `agent-ops` from `PATH`. From a checkout, run `plugin/scripts/agent-ops`.

## Install Agent Practice Sprawl for named units

Named-module runs require the standalone `agent-practice-sprawl` 0.2.0 console command on `PATH`.
Install it by following the [Agent Practice Sprawl installation guide](https://github.com/sengine-team/agent-practice-sprawl#install-and-run-agent-practice-sprawl).
Agent Ops asks that command's own Python environment to validate and read modules, so it does not
use a bundled Sprawl plugin. Repositories without a config may use only the `unassigned` module.

`agent-practice-sprawl.toml` is the current config name. Agent Ops still reads `sprawl.toml` and
`growth.toml` to preserve a legacy plan's scope, but a full `agent-practice-sprawl check` on either
old name asks the repository owner to rename it before checking.

| Command | What it does |
| --- | --- |
| `agent-ops start <length> [goal] [--title TEXT] [--description TEXT] [--handoff ID] [key=value]` | Declares a run with an explicit or auto-derived short title, prints its description (title ahead of ID), then `Bound when this session's next tool call runs.` `--handoff` links the run to an open standing build order and refuses an unknown or done handoff. |
| `agent-ops status [id] [--json]` | Shows one run, or every live run, with title, description, project, time remaining, progress, and blockers (`--json` for structured output). |
| `agent-ops resume <id>` | For the owner. Resumes a paused run, or a paused undeclared session by its session id. |
| `agent-ops end <id>` | Ends a run. Its sessions leave it on the owner's next prompt. |
| `agent-ops list [--json]` | Lists every run, newest first, with project, title ahead of ID, status, timing, progress, blockers, and concise description (`--json` for structured output). |
| `agent-ops events [--since 2h]` | Prints the event log after a cutoff, a length or an ISO time. |
| `agent-ops oversee [division] [--kind KIND] [--model MODEL] [--cwd DIR] [--focus] [--top-only]` | Starts or restarts standing General Staff (`oversee`, pinned to top) or a standing division leader (`<short>:ovr`). Desks default to `agy` with `gemini-4-neon-low`; pass `--kind` and `--model` to override. Passing `--focus` also applies `relabel` across managed Herdr tabs and panes before focusing. |
| `agent-ops chat [subject\|list] [--from-brief ID] [--repo DIR] [--division NAME] [--mode investigate\|build] [--kind KIND] [--model MODEL] [--task TEXT] [--no-focus]` | Opens or focuses an attended owner chat tab in the `chat` workspace (pinned first among interactive workspaces), or lists saved chat subjects (`chat list`). Owner chat sessions are a first-class role distinct from workers: they can queue and immediately deliver orders via `agent-ops handoff add <div_or_oversee> "<title>" "<message>"` and wake `oversee` via `agent-ops message oversee`, while `agent-ops brief add` prints a no-wake reminder. Read-only chat sessions may write their own `prompts/handoff-chat-<slug>.md` file. |
| `agent-ops layout [--dry-run] [--no-home]` | Enforces deterministic Herdr sidebar workspace order and applies `relabel` (or previews both with `--dry-run`) without closing panes. |
| `agent-ops relabel [--dry-run\|--apply] [--machine NAME] [--json]` | Previews (default / `--dry-run`) or applies (`--apply`) workspace-matching tab and pane names (`<workspace label>` for sole/primary tabs, `<workspace label>-<suffix>` for additional tabs) across managed Herdr workspaces without closing panes or renaming agents. |
| `agent-ops divisions [--json]` | Lists configured divisions (hierarchy, short acronyms, matched repos, open briefs, and live status). |
| `agent-ops handoff add <division> <title> <message> [--repo REPO] [--run LENGTH]`, `list`, `done`, `deliver` | Queues work for a division leader and lets the leader mark it done. Live division leaders continue picking up open handoffs, ready backlog and authorized garden fixes. `--run 8h` opts into a timed build order. The leader starts linked batches with `--handoff <id>`. First delivery covers an order with no linked runs. Each linked run can get one notice after its workers stop. A missed grace period files one blocker and marks the order `stalled`. |
| `agent-ops dispatch <repo> "<task>" [--mode build\|investigate\|review\|garden\|release] [--profile NAME] [--machine NAME\|auto] [--workload CLASS] [--gpu] [--gpu-gib N] [--dry-run] [--allow-tag NAME@COMMIT] [--allow-push REMOTE REF] [--interactive] [--kind KIND] [--model MODEL] [--strength light\|balanced\|max\|frontier] [--effort low\|medium\|high\|xhigh]` | Starts one scoped worker in the division's `<short>:ao` workspace. `build` workers get their own git worktree on this machine. `agent-ops tick-dispatches` merges a finished build only after the worker files an `info` brief whose title or summary says `gate: pass` and includes `commit: <full SHA>` of the branch tip. A missing or different SHA stays unmerged. It holds the merge while any `decision` or `blocker` brief for the run is still open, and opens a lead `protected-config` hold when the diff touches a protected verification path. A remote `--machine` launch skips the local worktree and uses the remote workspace. Omit `--machine` to use `default_machine` from the local host file. That stays local unless `default_machine = "auto"` and an enabled `[[offload]]` host exists. `--machine local` forces this machine. `--machine auto` includes this machine and the enabled `[[offload]]` hosts. `--workload` defaults from `--mode`. Dispatch estimates the repository workload, records it in the dispatch metadata, and prints it in the dry-run or dispatch summary. `--gpu` marks a GPU need of 6 GiB, and `--gpu-gib N` sets the amount. GPU work over an offload host's `gpu_vram_gb` stays on this machine. `--dry-run` prints the estimate and chosen machine without launching. When `--kind` is omitted, `--strength` and `--effort` are forwarded to quota-select. Use `--strength light` to request a lower-cost model tier. The legacy spelling `--strength fast` still works. An explicit `--model` replaces the picked model. `--profile` selects a coarse capability profile (`investigate`, `release`, `python-build`, `rust-build`, `cpp-build`, `web-build`, `docs-only`, or `full`). Omit it to derive the profile from `--mode` and the repository fingerprint. Local Claude launches pass `--settings` with that profile's `enabledPlugins` keep-set. Local Codex launches pass matching `-c plugins.<id>.enabled=false` overrides. Grok and Agy stay unscoped. `--mode release` needs at least one `--allow-tag` or `--allow-push`; see [Release workers](#release-workers). |
| `agent-ops dispatch-archive DISPATCH_ID --evidence TEXT` | Archives an unbound provisional local launch record or a closed/incomplete remote launch record (no worktree record, not `launching`, remote status not `active`, and no active retirement hold). Files an `info` brief in the dispatch's division and moves the JSON record to `dispatch-archive/`. |
| `agent-ops offload list [--json] [--probe]`, `status [--json]`, `enable NAME`, `disable NAME`, `cleanup [--dry-run] [--json]`, `sync [NAME]` | Lists portable offload hosts from the local host file. `status` and `list --probe` add live SSH reachability and CPU/RAM use. `enable` and `disable` rewrite `enabled` for one named host. `cleanup` removes clean, merged, expired remote `dispatch-*` workspaces and leftover merged `dispatch/*` branches, and leaves dirty or unmerged trees in place. `sync` fast-forwards clean warm base clones at each enabled host `repo_root` to `origin/master` and leaves active or dirty worktrees alone. |
| `agent-ops message <target> --subject WORDS [--body TEXT] [--kind auto\|followup\|wake] [--delivery idle-only\|force] [--timeout-minutes N] [--json]`, `agent-ops message check-stale [--json]` | Sends a follow-up or wake. The default `idle-only` delivery holds until the pane is idle with an empty composer; when cleanly held for a resolved busy, focused, not-interactive-ready, or nonempty-composer pane, it prints the hold detail to stdout and exits `0` (keeping the durable receipt held for retry; unresolved targets and errors still exit non-zero). `force` interrupts a working pane, still refuses WalkyTalky and PTY prompts to `oversee`, records a durable receipt, and verifies submission. Worker and peer follow-ups use Collie WalkyTalky when `collie` is on `PATH`, otherwise an idle-gated Herdr prompt. `oversee` never receives WalkyTalky or a PTY prompt: auto and follow-up file an info brief and inbox receipt, and `--kind wake` queues the inbox receipt only. `check-stale` retries pending, held, or failed receipts and escalates a message still undelivered past its timeout. |
| `agent-ops trust-codex-hooks [--plugin ID]... [--all-local] [--dry-run]` | With no plugin named, trusts this snapshot's own five Codex hooks after an install or update, through `codex app-server`. `--plugin name@marketplace` (repeatable) and `--all-local` do the same for other owner-local plugins. Each plugin is refused, trusting nothing of it, when its installed copy differs from its source. |
| `agent-ops hold add KEY --reason TEXT --authority owner\|lead`, `list [--all] [--json]`, `release ID [--note TEXT]`, `retier ID --authority owner\|lead --reason TEXT` | Stores, lists, releases, or corrects the authority of merge holds keyed by dispatch id, run id or branch. `tick-dispatches` and `integrate` refuse to merge past an open hold. They also store a hold for each `hold: <reason>` line in a worker brief, open an owner `live-config` hold when the diff touches a path a `~/.config` symlink points into, and a single `tick-dispatches` merge opens a lead `protected-config` hold when the diff touches a protected verification path. An owner hold is released from a plain terminal, or by an interactive session with `--owner-said`. See [Merge holds](../docs/features/merge-holds.md). |
| `agent-ops brief add\|list\|resolve` | Files, lists, or resolves deterministic division briefs rolled up into `garden/latest.md`. `brief add` wakes the owning division desk on all worker result briefs (`--run`, including passed gates and `--work history`), `decision`/`blocker` briefs, and briefs needing attention, while `tick-dispatches` auto-acknowledges unread notices for quiet merged results (passed gates and `--work history`). Default `list` omits heartbeats unless `--include-heartbeats`, `--status resolved`, or `--all` is set. Routine info is omitted on the unscoped default view with no `--status` or `--severity` filter, and on `--for-oversee`. A division, including the `AGENT_OPS_DIVISION` or `AGENT_RUNS_DIVISION` default, keeps routine info unless `--for-oversee` is set. `--all` shows the unfiltered history. |
| `agent-ops auth status [--host HOST] [--json]`, `auth signin` | `status` shows read-only sign-in state per host and agent. `signin` opens one Herdr tab per needed login in the `URGENT-agent-login` workspace and moves that workspace to the top. It runs each login locally or over `ssh -t` to the host's configured SSH name; remote Codex logins use `codex login --device-auth`. No agent is involved. |
| `agent-ops pipeline [<repo> "<task>" \| --dispatch ID] [--kind KIND] [--model MODEL] [--strength LEVEL] [--effort LEVEL] [--review-kind KIND] [--review-model MODEL] [--review-strength LEVEL] [--review-effort LEVEL] [--base BRANCH] [--poll-interval SEC] [--timeout DUR] [--push \| --local-only] [--remote NAME] [--json]` | Drives `build -> verify clean commit -> review -> fast-forward merge` deterministically without manual polling. Defaults both build and review stages to config / `agent-practice-quota-select` task routing. `--strength` and `--effort` (and the `--review-` pair) are forwarded when that stage's kind flag is omitted. Pushes only when `--push` is explicitly passed. |
| `agent-ops verify [--repo PATH] [--base REV] [--candidate REV] [--target REV] [--run] [--full] [--json]`, `agent-ops verify-batch clear [--repo PATH]` | `verify` classifies a diff into its verification tier and optionally executes the selected recipe (`--run`) or records a full clean-HEAD check (`--full`). `verify-batch clear` safely archives and clears an orphaned pending verification batch on `master` (requiring a clean working tree and refusing if any pending batch commit is already an ancestor of `master` HEAD); held-batch blocker briefs reuse open briefs with a 30-minute cooldown per held commit tip. |
| `agent-ops clean [--include-done\|--keep-done] [--include-idle] [--idle-grace 10m] [--nudge-grace 30m] [--session-age 7d] [--force] [--dry-run] [--apply] [--host-sessions]` | Closes unfocused finished (`done`, `exited`, `stopped`) and stale `idle` ephemeral worker panes in `<short>:ao` / `ao` and prunes stale session files. Live `int:*` tabs stay open regardless of age or handoff. Dispatched worker panes require a deterministic completion receipt (manual `info`/`blocker` brief, clean committed worktree when active, and no live background task or non-MCP child command) before closing unless `--force` is passed, and skipped panes are reported with reasons. In a live run's unit worktree, finished panes close once the unit is merged or completed as read-only (clean worktree, no unmerged commits), and superseded respawn panes close automatically; active, blocked, unmerged, dirty, remote, and integrator worktrees stay held until the run ends or `--force` is passed. After `--nudge-grace` idle with uncommitted edits, it prompts the worker once to commit or file a brief. Each pass also previews bounded cleanup of aged state, dead-PID tmp entries, and merged dispatch worktrees. Pass `--apply` to delete those items. `--host-sessions` includes optional host log and cache retention. |
| `agent-ops garden [--since 24h] [--division NAME] [--repos DIR ...] [--output PATH] [--min-cache-hit-rate FLOAT] [--retention-days N] [--dry-run] [--apply] [--host-sessions] [--json] [--notify] [--wake]` | Runs a read-only trace, division briefs, Sprawl, docs, ledger, Herdr, ad-hoc shell, systemd, nightly-review, and token/cache-efficiency digest, writing `garden/divisions/<name>.md` and `garden/latest.md`. Each pass archives aged briefs, decisions, and handoffs unless `--dry-run` is set. Default retention is 3 days. Each pass also previews bounded cleanup of aged state, dead-PID tmp entries, and merged dispatch worktrees. Pass `--apply` to delete those items. `--host-sessions` includes optional host log and cache retention. `garden --apply` is refused for dispatched workers. |
| `agent-ops usage [--since 24h] [--division NAME] [--repo NAME] [--run ID] [--host HOST] [--model NAME] [--min-cache-hit-rate FLOAT] [--min-turns N] [--transcript PATH] [--turns] [--json]` | Summarizes multi-host token and prompt-cache efficiency grouped by division, repo, run/dispatch, host, and model, and flags multi-turn low-cache-hit outliers. |

The scheduled delivery pass can wake an idle division leader when ready work remains and Herdr shows no active workers. It checks the local workspace and configured offload peers. Fresh docs and Sprawl findings for the division's own repositories can trigger pickup. The same work can prompt another check after 30 minutes. Use `agent-ops divisions pause <division>` to hold pickup and `resume` to release it. A run or dispatch record without a live worker does not block pickup.

These commands serve a run with units, and the orchestrate-run skill uses them:

| Command | What it does |
| --- | --- |
| `agent-ops units init <plan.md>` | Reads the plan's `## Units` table into `units.json`. The owner's request to run the plan authorizes the initial units. A changed plan needs an owner reply of `approve`. |
| `agent-ops units check` / `restore` | Lists changes since approval / rewrites `units.json` from the approved copy. |
| `agent-ops units done <unit>` | From the unit's claimed worktree, runs its approved check and marks the unit done if it passes. |
| `agent-ops units block <unit> --reason TEXT` | Marks a unit `blocked` and records the blocking session so consult blocks cannot be silently cleared by another worker. |
| `agent-ops units unblock <unit>` | Puts a unit the integrator blocked back to todo. A new spawn reuses its worktree and branch. |
| `agent-ops consult record <unit> --verdict approve\|block` | Records a `plan_sha`-bound consult ruling that satisfies (or blocks) high-irreversibility or policy-added unit spawns. |
| `agent-ops tick [id] [--dry-run] [--wake]` | Runs one T0 dispatch pass under `tick.lock`. Integrates done writable units and spawns ready units up to the worker cap. Consult and backlog wakes stay pending while legacy Herdr wake delivery is deferred. |
| `agent-ops claim [unit]` / `release` / `need <text>` | A worker claims a unit, gives it up, or notes what it needs from outside. |
| `agent-ops spawn <unit> [--kind claude\|codex\|grok\|agy] [--resume]` | Makes the unit's worktree, starts a worker in the project's dedicated `agent-ops:<project>` herdr workspace (tagged via `herdr` metadata), and sends it the unit's brief. If the host agent waits on a startup prompt (folder trust, hooks review), the owner answers it and `--resume` then sends the brief without making anything new. |
| `agent-ops integrate [--continue] [--check CMD]` | Merges done units into `run/<id>/integration` and blocks a unit that leaves its modules, conflicts or fails a check. |
| `agent-ops reconcile-landing RUN UNIT COMMIT --receipt BRIEF` | Records an approved unit already landed on the primary branch with a passing gate receipt. The run awaits manual completion. |
| `agent-ops integrator reset <run>` | For the owner. Clears the run's integrator session. |
| `agent-ops drain <run> [--grace S]` | Sets the run to draining. Each worker's next call is told to commit WIP, release and stop. Claims and spawns are refused. The grace period is 600 s by default. |
| `agent-ops drain --report <run> [--wake]` | After the grace period, lists sessions still holding claims and queues one drain notice per held unit. Read it with `agent-ops handoff list --division session:<session-id> --inbox`. The report also prints the owner's pane-close command. |

`agent-ops status <id>` for such a run shows each unit's state (todo, claimed, done, blocked
or merged), the claims with their age, collisions, merges, the agent budget used and the last
progress.

The length is `8h`, `90m`, `"till 6am"`, `"until 18:30"` or `overnight`, which runs until 07:00.
The options are `agents=N`, `stuck=60m` and `per_item=N`. Exit codes are 0 for done, 1 for an
unknown run or a refused change, and 2 for bad arguments.

`start` cannot bind its own session through the environment, because a running session's
environment cannot change. The hook binds that session when its own shell call was
`agent-ops start` itself and the first output line names a run made in the last 60 seconds
that no session has joined. A paused session is never bound or rebound. `start` also leaves a note that lets one new
session in the same folder join within 120 seconds. A session launched with
`AGENT_RUNS_RUN_ID=<id>` exported joins that run, and `AGENT_RUNS_HOURS=<n>` declares a
headless run.

## Build dispatch from a repository subdirectory

Pass the subdirectory registered to the division as the dispatch target. Agent Ops uses
that path to select the division's `<short>:ao` workspace and creates the worktree for the
containing Git checkout. The worker starts at the new worktree root, where it can run the
repository gate. Use paths relative to that root in the task brief.

## Set the integration branch for build dispatches

`agent-ops tick-dispatches` merges a finished build into one integration branch. It picks
that branch in this order:

1. The repository's local git config key `agent-ops.integrationBranch`. It is never committed,
   so a fork can set it without adding a commit to a `master` that tracks upstream:
   `git -C <repo> config agent-ops.integrationBranch local/integration`.
   The branch must exist locally.
2. A committed declaration on the local `main` or `master` branch: `base` in
   `agent-verify.toml`, or "The integration branch is `<name>`." in `AGENTS.md`.
3. The local `main` or `master` branch, or a declaration on `HEAD` when neither exists.

A dispatch branch that is already in the integration branch counts as merged, whichever
branch the primary checkout is on. Its worktree and branch are removed, and no "Dispatch
integration deferred" blocker is filed. Any other merge still needs the primary checkout to
be clean and on the integration branch.

## No hook ever sets failClosed

The hook allows every call it cannot judge. A crash exits 0 and logs `hook-error`. The Grok hook
file never sets `failClosed`, so a broken install never blocks Grok or its subagents. The Codex
plugin check pins the Codex hook file whole, so `failClosed` cannot slip in there either.

## Repository maintenance commands

| Command | Result |
| --- | --- |
| `agent-ops maintenance run --repo ID [--dry-run] [--json]` or `agent-ops maintenance run --all [--dry-run] [--json]` | Checks a single configured repository or every repository in `maintenance.d`. A dry run skips saving findings. |
| `agent-ops maintenance status --repo ID --json` | Prints stored checks, issues, and findings. |
| `agent-ops maintenance ack --repo ID --finding ID --revision REVISION` | Marks the matching stored revision reviewed. |

See the [maintenance configuration and reports](../docs/features/repository-maintenance.md) and the [timer setup](../README.md#install-for-one-host).

## Install

Follow the [repository installation instructions](../README.md#install-for-one-host). Observe mode logs `would-pause` events. A rule pauses runs when the owner sets it to enforce.

| Host | Hook file | Timeouts |
| --- | --- | --- |
| Claude | `hooks/hooks.json`: SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure and Stop | 5 s for tool events, 10 s for the rest |
| Codex | `hooks/codex/hooks.json`: SessionStart, UserPromptSubmit, PreToolUse, PostToolUse and Stop | 5 s for PreToolUse, 10 s for the rest |
| Grok | `hooks/grok/agent-ops-gate.json`: the Claude events without PostToolUseFailure, plus SubagentStart | 5 s for tool events and SubagentStart, 10 s for the rest |
| Antigravity (`agy`) | `hooks.json`: SessionStart, PreInvocation, PreToolUse, PostToolUse and Stop | 5 s for tool events, 10 s for the rest |

Codex gives PostToolUse time to finish recording a tool result when parallel calls share a
session lock.

Claude sends a failed shell call only as PostToolUseFailure, so Claude registers it. A Grok
subagent has its own session id, so Grok registers SubagentStart to link it to its parent. Every
tool event uses the matcher `*`. Start a new Grok session or run `/hooks reload` after installing.

Codex keeps hook trust in `~/.codex/config.toml` under `[hooks.state."<key>"]`, once for every
session. Each hook's hash there has two parts: the hook definition and the whole installed plugin.
So every agent-ops update marks all five hooks modified, and each new Codex session stops at
"Hooks need review". `./install.sh codex` therefore ends with `agent-ops trust-codex-hooks`. It asks
`codex app-server` for its hook list and trusts an agent-ops hook only when its key, command and
source match the shipped `hooks/codex/hooks.json` and the installed plugin is byte-for-byte this
snapshot's `plugin/` tree, with matching exec bits and no symlinks. Any mismatch trusts nothing,
and it never trusts another plugin's hooks. After writing, it lists the hooks again and checks that
Codex trusts the same hash over an unchanged tree. If trust does not stick, the Codex install
fails, so a broken install is never silent.

`--plugin name@marketplace` applies the same rule to the owner's other plugins, and
`--all-local` to every enabled one. A plugin qualifies only when its marketplace in
`~/.codex/config.toml` is `source_type = "local"`, the plugin folder lies inside the marketplace
folder, and the current user owns, and nobody else can write, the marketplace folder, the plugin
folder, `marketplace.json`, `plugin.json`, the hooks file and every folder between them. Its hooks file is the one `.codex-plugin/plugin.json` names, or
`hooks/hooks.json`. A hook Codex already trusts over a source that has since moved on is reported
as "trusted earlier" and needs nothing. Codex's content hash ignores `__pycache__` folders and
`.pyc` files, and so does the tree check, so bytecode a hook writes into the cache changes neither.

Every launch also checks before it starts Codex. `herdr_verify.start_agent_verified` asks
`codex app-server` for the hooks of the session's folder, re-trusts any owner-local plugin's hooks
that pass the rule above, and starts another host instead if a hook is still untrusted or the
check fails. The owner chose that host on 2026-12-09: claude, grok or agy, whichever
`agent-practice-quota-select` ranks best for the launch's task, the same pick dispatch makes when
`--kind` is left out, with Codex left out. The replacement gets its own role's default model
flags. Claude starts only when the selector is not installed or gives no answer. If Herdr does not report the pane's folder, the check fails rather than guess one. It
files one `decision` brief in the caller's division listing the untrusted keys; later launches
that hit the same keys, with the worktree path left out, reuse that brief while it is open. A
plugin whose files cannot be read is refused alone, and the others are still re-trusted. Dispatch, spawn and route
launches pass a way to open a new pane, and so does leader rotation, which opens a new tab in the
leader's workspace. A hook dialog that appears anyway closes the stuck pane and starts the chosen
host in a new one. If that host fails too, rotation closes the new pane and keeps the old leader.
The dispatch, spawn, route and rotation results and the brief name the host that replaced Codex.

The Grok installer is maintained in `hooks/grok/install_grok_hooks.sh`.

## Config: every rule starts in observe mode

The config file is `$XDG_CONFIG_HOME/agent-ops/config.toml`, which falls back to
`~/.config/agent-ops/config.toml`. A missing file gives the defaults below.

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

`[permissions]` defaults to `bypass` paired with hard deny rules (`agy --dangerously-skip-permissions --settings '{"permissions":{"deny":[...]}}'`, `claude --dangerously-skip-permissions --disallowedTools ...`, `grok --always-approve`, `codex --yolo`) plus matching `PreToolUse` enforcement in `hook.py`/`mode_gate.py` across all four hosts (Grok omits `--deny` CLI flags under `bypass` and enforces the full default and custom `deny_commands` set in the `PreToolUse` hook so Grok 2.0.21 does not prompt on compound shell commands). Routine repo scripts, local-network ops, verification, and ordinary branch `git push` run without modal prompts while release/publish/tag/force-push actions (`gh release`, tag writes such as `git tag -a` or `git tag -d`, `git push --tags`, `git push --force`, `npm/cargo/uv publish`, `sudo`, `pkexec`, `rm -rf /`, `rm -rf ~`, secret files) and `scope_gate`/`mode_gate` boundaries stay hard-denied. Stricter `auto`, `accept-edits`, or `prompt` modes remain available per role via `[permissions]` or `--permissions`; explicit permission flags in `[tiers]` always take precedence.

Read-only tag queries pass in every session: `git tag` with no name, `git tag -l`, `--list`, `--contains`, `--points-at`, `--merged`, `-n`, plus `git describe` and `git for-each-ref refs/tags`. The hooks still block any `git tag` that creates, moves or deletes a tag.

### Settings for one machine

Host names, paths and addresses belong in local configuration, not in this repository. Each
setting is optional.

```toml
[paths]
projects_root = "/srv/projects"        # default: ~/projects

[dashboard]
origin = "https://workstation.example.ts.net:8447"  # default: loopback only

[desks]
sleep_timer = true                     # a full install then schedules desk sleep

[release_hosts]                        # rollout order, host name = install layout
"server" = "inventory-first"
"laptop-2" = "legacy-copy"
"laptop" = "snapshot-without-bundle"
"workstation" = "full-providers"

[divisions.scans]
repos = ["/srv/projects/scans/nested-app"]  # a repo below the projects root needs its path
excluded_repos = ["sc-png-optimizer"]       # directory names this division never matches
```

`AGENT_OPS_PROJECTS_ROOT` overrides `projects_root`, and `dashboard serve --origin` overrides
`origin`. Every release host needs the same `[release_hosts]` table. Without the table, the
example hosts above apply, so a release cannot name a real host.

Some tools read an environment variable instead:

| Variable | Used by | Value |
| --- | --- | --- |
| `SPRAWL_SCAN_ROOT` | `agent-sprawl-full-scan.service`, from `~/.config/agent-ops/sprawl-full-scan.env` | Repository to scan each week |
| `BUILD_SCRATCH_ROOT` | `just test` and `just ci` | Scratch directory; default is `TMPDIR`, then `/tmp` |
| `SIMBOX_MAC` | `just ci-macos` | Path to `simbox-mac`; default is the one on PATH |
| `AGENT_OPS_MAIN_HOST` | `scripts/remote-unit.py` | Short name of the coordinating host |
| `AGENT_OPS_REMOTE_HOST` | `scripts/remote-workspace.bash` | SSH name of the remote worker host |

### Weekly portfolio scorecard

After the full scan, `agent-sprawl-full-scan.service` runs `agent-practice-sprawl portfolio` when
`~/.config/agent-practice-sprawl/portfolio.toml` exists. The report goes to
`~/.local/state/agent-practice-sprawl/portfolio/latest.md`. The service fails if either step fails, and its journal
names the step. `roots` names folders whose direct children are Git repositories:

```toml
# Scan direct children of a projects folder outside live configuration.
roots = ["~/projects"]
exclude = ["unrelated-repo"]
vulnerability_lookup = false
```

Set `vulnerability_lookup = false` to keep the portfolio from sending package names and versions to osv.dev.
The service also runs the scorecard offline under `unshare -rn`, which needs unprivileged user namespaces.

### Release workers

A release worker may create exactly the tags and push exactly the refs its dispatcher named, and nothing else. A division leader uses it only for a release the owner approved, naming the repo, the tag and the commit:

```sh
agent-ops dispatch agent-knowledge "Release v0.1.5 per the owner's approval" --mode release \
  --allow-tag v0.1.5@<commit> --allow-push origin refs/tags/v0.1.5
```

- `dispatch` checks the tag name and the push ref with `git check-ref-format`, checks that the remote exists, and resolves the commit to its full hash. It refuses refs that start with `+` or contain `:`.
- The grants travel in the worker's `AGENT_OPS_RELEASE_AUTH` environment variable. The worker brief names the exact commands, for example `git tag -a v0.1.5 <full-hash> -m v0.1.5` and `git push origin refs/tags/v0.1.5`.
- The isolation guard allows `git tag [-a] [-m <message>] <name> <commit>` only for a granted name and commit, and `git push <remote> <ref>...` only for granted refs, with no options. Commands must run inside the assigned repo, without `cd` and without shell expansion.
- Everything else stays blocked: other tag writes, other pushes, force-push, `--tags`, `gh release`, package publish, `sudo` and `pkexec`. The worker runs in the repo itself, with no worktree, and follows the `release-and-deploy` skill.
- This is a proof of concept. It adds no signing, provenance or extra approval gates.

In observe mode a rule logs `would-pause` and pauses nothing. In enforce mode it pauses the run.
The rules are `no-progress`, `gate-repeat`, `defect-repeat`, `repeat-call`, `ping-pong`, `no-tool-turns`,
`agents-per-item`, `deadline`, `max-agents`, `gate-rate`, `undeclared-idle`,
`undeclared-agents` and `reread`. `reread` always observes, whatever the file says. A broken
file or value is skipped and logged as `config-error`.

`defect-repeat` fires when one defect fails the same way after 4 repair attempts. A defect is a
gate, repo and first failure line. Unlike `gate-repeat`, a write to a covered file does not reset
it; a passing run of that gate closes it, new failure output restarts the count, and a run start
clears it. A session keeps at most 8 defects. The rule ships in observe mode.

### Sprawl approvals for managed checks

The owning division lead handles routine Sprawl findings within verified remit
and records an expert-backed disposition. Check approval wording in plans and
draft ADRs against the governing rule or owner record. For a question already
qualified as a `binding-rule` gate within the division's remit, the lead files
an info brief with the absolute repo path and puts the decision ID and exact
Sprawl scope on separate summary lines. General Staff verifies the current dialog and a matching grant, then
runs `agent-ops decisions local ID BRIEF --scope SCOPE`. The question leaves
the owner queue and stays in the decision history. An explicit human
reservation recorded through `qualify` keeps the question in the owner queue.

Agent Ops supplies scoped Sprawl approvals to dispatched workers, parallel-run workers,
and checks it runs for those workflows or Garden. A worker receives the approvals when
its pane opens. The same environment reaches its Sprawl commands and Stop hook.

The owner records the delegation in Agent Ops' local `config.toml`. Use the
absolute resolved path to the primary checkout and the configured name of its owning
division. The evidence must identify the owner ruling that grants that remit.

```toml
[[sprawl_delegations]]
repo = "/work/example"
division = "example-division"
kinds = ["plan-budget", "redesign", "limit-weakening", "edge", "new-module", "capability", "accepted-cap", "external-dep"]
evidence = "b-YYYYMMDD-HHMM-xxxx"
```

Omit `repo` only for a standing delegation that applies to every repository
assigned to that division. To limit the remit to one plan path or module, keep
`repo` and set `target`. For a one-time ruling, verify the approved revision
and conditions when recording the lead's decision. The target matches by name.

After verifying the delegation and the expert opinion for the exact decision, the
lead or General Staff records the approval in `sprawl-approvals.json` in the Agent
Ops state directory. File the lead's decision as a `decision` brief in the owning
division and the expert opinion as an `info` brief. Give both briefs the same
absolute repo path and put the exact scope, such as `plan-budget:docs/plans/parser.md`,
on a line of its own in each summary. Then run this from the primary checkout:

```sh
agent-ops decisions sprawl-grant --kind plan-budget --target docs/plans/parser.md \
  --decision b-YYYYMMDD-HHMM-yyyy --expert b-YYYYMMDD-HHMM-zzzz
```

The command runs the same check as the export, picks the matching delegation, and
appends one row to the JSON array. It refuses dispatched workers, worktrees, and
any row the export would ignore, and it prints the Sprawl lines the grant exports.
Resolve the decision brief once the grant is recorded. A recorded row looks like
this:

```json
[
  {
    "repo": "/work/example",
    "overseer": "example-division",
    "kind": "plan-budget",
    "target": "docs/plans/parser.md",
    "verdict": "approve",
    "decision": "b-YYYYMMDD-HHMM-yyyy",
    "delegation": "b-YYYYMMDD-HHMM-xxxx",
    "expert_opinion": "b-YYYYMMDD-HHMM-zzzz"
  }
]
```

A `plan-budget` target uses the exact repo-relative plan path. A `redesign` target
uses the exact module name. Seven more kinds govern structural config, guardrail,
and dependency changes against the primary checkout's `agent-practice-sprawl.toml`:

- `limit-weakening` with target `module.<name>.budget_lines-><N>` lets an existing
  module's budget rise to at most N. Agent Ops exports
  `limit-weakening:module.<name>.budget_lines` while the primary checkout's budget is
  below N and the checked checkout's budget is at most N.
- `edge` with target `<from>-><to>` covers a new import between two existing modules.
  Agent Ops exports `limit-weakening` lines for `module.<from>.may_import`,
  `module.<to>.consumers`, and each `baseline:edges/<from> -> <to> : <file>` entry
  for a file of `<to>`. A charter line is withheld when the primary checkout
  already lists the name or the checked checkout adds any other name to that list.
- `new-module` with target `<module>` (expert-recommended brand-new module) or
  `<parent>-><child>` (structural split of an existing module of any size,
  including `<=2,500` lines, with zero new code and zero new dependencies),
  executed directly without batching. Agent Ops exports
  `limit-weakening:module.<child>.budget_lines` (and
  `limit-weakening:module.<parent>.split` for splits) while `<child>` is absent
  from the primary checkout and adds no unvetted `external` deps (and, for splits,
  no new files or code edits).
- `capability` with target `<module>-><cap>` lets an existing module's charter
  declare a Sprawl capability that matches existing code. Agent Ops exports
  `limit-weakening:module.<module>.capabilities` only when the checked checkout adds
  no other capability and leaves the module's files unchanged.
- `accepted-cap` with target `guardrails.max_accepted-><N>` lets
  `[guardrails] max_accepted` rise to at most N only when every newly added accepted
  edge in `.agent-practice-sprawl/baseline.json` carries an expiry `<= 90` days and
  no non-edge accepted entry is added. Other guardrail raises stay owner tier.
- `external-dep` with target `<module>-><package>` lets an existing module's
  `external` list add a third-party dependency when the independent expert info
  brief also includes the exact attestation line
  `external-dep beats-custom=true license=compatible health=ok spend=0`. Agent Ops
  exports `limit-weakening:module.<module>.external` only when the checked checkout
  adds no other external dependency.
- `exact` with target `growth.tests`, `module.<from>.exceptions.<import>` or
  `module.<child>.budget_lines` covers one change to one committed charter. It needs
  `--parent`, `--review-by` (at most 90 days out) and one `--importer` for each file,
  and a delegation row that names the repo. Both briefs carry the line
  `exact:<target> parent=<commit> charter=<path>@<blob> importers=<a,b> review_by=<date>`,
  and the decision brief also carries
  `independent-reviewer=<name> independent-of-lead-and-work=true`. The grant exports
  nothing when the charter holds any other change, so commit unrelated charter edits
  first. A carved child (`module.<child>.budget_lines`) needs a charter inside the
  source repo, and it does not cover the `module.<parent>.split` finding that a carve
  can raise, such as `module.tests.split`. Exact grants never cover that finding.

  If `[sidecars.<name>]` keeps the repo's charter in a separate Git repository, only
  `growth.tests` and module exceptions can be granted. `--parent` and the blob come from
  that repository, whose integration branch is `master` unless its `agent-verify.toml`
  names another. Both briefs also carry `source-commit=<commit>`, the source repo's HEAD
  that the reviewer read. The grant exports nothing once a listed file's content or mode
  in HEAD, the index or the working tree differs from that commit, and it is refused if
  the source repo's HEAD moves before you record it. Pass the source repo as `--repo`,
  edit the charter in the sidecar, and run `agent-ops decisions sprawl-check` in the
  source checkout. A worker launch does not carry a sidecar grant. No `[[sprawl_roots]]`
  row is needed; that table is for a charter in a subfolder of the repo itself.

Each of these lines lapses once the change lands in the primary checkout. An
unreviewed digest-only weakening, a paid or unvetted/incompatible-license
dependency, a capability adding new code on an existing module, or another
guardrail/hard-limit raise stays with the owner. Agent Ops checks the owning division, repo, decision
kind, and delegation reference before exporting the grant. It exports
`AGENT_PRACTICE_SPRAWL_APPROVAL_CONTEXT` together with
`AGENT_PRACTICE_SPRAWL_APPROVAL_ROOT`, the absolute resolved path to the checkout
that runs the check. Use a Sprawl version that honors the checkout binding.
Launch a new worker to pick up a changed delegation or approval.

The owner remains the approval authority in independent sessions. Creative
direction, non-preapproved live installs, external/production releases (normal
fast-forward git pushes stay lead tier), spending, destructive actions (except
carved-out lead dispositions such as `expired-monitor-cleanup`,
`host-clean-dead-tmp` and `archive-superseded-branch`), and external
communications each require separate owner approval.

## State layout

State lives in `$XDG_STATE_HOME/agent-ops/`, which falls back to `~/.local/state/agent-ops/`.

| Path | Holds |
| --- | --- |
| `runs/<run id>/run.json` | The run record: limits, status, sessions, repos and counters. |
| `runs/<run id>/report.md` | The report the agent writes when its run pauses or ends. |
| `sessions/<session id>.json` | What the hook remembers about one session between calls. |
| `reports/<session id>.md` | The report of a paused undeclared session. |
| `events.jsonl` | One JSON line per event: `declare`, `adopt`, `pause`, `would-pause`, `resume`, `wrap-up`, `end` (also when the deadline ends a run), `hook-error` and more. |
| `adhoc/<repo>-<hash>.jsonl` | Passive `PreToolUse` log of ad-hoc shell calls (`http-call`, `remote-op`, `repo-script`, `inline-script`, `service-op`) per repository, redacted and summarized by `agent-ops garden --since <window>`. |
| `usage/sessions/*.json`, `usage/bindings/*.json`, `usage/completions.jsonl` | Multi-host session transcript bindings, normalized per-turn and cumulative token/cache snapshots, and dispatch/unit completion attributions read by `agent-ops usage` and `agent-ops garden`. |
| `pending/`, `newcomers/`, `children/` | Binding notes for new sessions and Grok subagents. |
| `markers.json` | Which run each adopted marker became, so a marker whose run ended is not adopted again. |

Every file and folder is written readable by other users (0644 and 0755).
The hook deletes session, pending, child and newcomer files untouched for 7 days.
