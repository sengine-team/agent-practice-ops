---
kind: reference
status: active
last_verified: 2026-12-15
---

# Agent Practice Ops

Agent Practice Ops sets deadlines and agent caps for automatic runs and records progress through Claude Code, Codex, Grok, and Antigravity (`agy`) hooks. The plugin ID and command are both `agent-ops`. See the [plugin reference](plugin/README.md) for commands, hook events, and state.

## Place in the Agent Practice suite

Ops launches and watches agent work. Sibling tools keep their own jobs. [Suite integration](docs/architecture/suite-integration.md) is the full account.

- Herdr hosts standing desks, owner chat sessions, and workers. Configured workspace prefixes stay within ten characters as a convention. Standing `oversee` and division desks (`<short>:ovr`) are pinned by default to `agy` (`gemini-4-neon-low`), overridable via `--kind` and `--model`. Owner chat sessions (`agent-ops chat <subject>` or `--from-brief <id>`) open in the `chat` workspace (pinned first among interactive workspaces), accept `--kind` and `--model`, and act as a first-class role distinct from workers: they can queue and immediately deliver orders via `agent-ops handoff add` and wake `oversee` via `agent-ops message oversee`, while `agent-ops brief add` prints a no-wake reminder. Every tab and pane Ops creates is labelled `<workspace label>` when sole or primary, and `<workspace label>-<suffix>` when another tab shares that workspace (for example, `books:ao-workshop-epubcheck` or `books:ovr-int-api-design`). `agent-ops relabel` previews renames in dry-run mode (pass `--apply` to rename), and `agent-ops oversee --focus` and `agent-ops layout` apply it without closing panes.
- `agent-practice-quota-select` picks a host when `--kind` is omitted. Dispatch forwards `--strength` and `--effort`. Codex hook-trust fallback excludes Codex and takes the next scored host, or Claude if quota-select returns none.
- Dispatch pre-approves Claude and Codex folder trust for the launch directory before the worker starts.
- Agent Practice Builds PreToolUse denies raw suite commands when a justfile has `test`, `ci`, or `check`, and tells the agent to use those recipes and `wait-for-cpu`. Build-worker briefs tell the worker to run `wait-for-cpu` before heavy `just ci` when parallel builds may be active and the command is on `PATH`.
- Garden runs Sprawl and Docs checks and reports failures. `agent-ops check-worker` runs Sprawl and test-audit. Neither command rewrites those gates.
- `suite-doctor.sh` in Agent Practice Suite checks installed host plugins, staged hashes, and symlinks. Ops install registers this plugin. Suite-doctor verifies that installed state.

## Standing desks, wakes, cleanup, and offload

- **Idle-lead wake-ups:** Worker answers and decision/blocker briefs, stuck dispatch integrations (`conflict`, `failed`, `held` in `tick-dispatches`), and single-run `tick --wake` passes queue deduplicated notices in the canonical division inbox and wake idle `<short>:ovr` desks via the shared idle-desk pointer gate. Busy desks retry owed pointers once idle. A passed gate, a history record and a merge need no action, so they wake no one, and `tick-dispatches` closes unread notices about dispatches that have merged. A failed gate, a hold, a decision or a blocker stays unread.
- **Narrowed owner-approval gate:** Division leads with independent expert review execute expert-recommended new modules, structural module splits of any size (including `<= 2,500` lines), and normal fast-forward git pushes directly without batching. Owner approval is reserved for creative direction, non-preapproved live host installs, external/production releases, spend, non-carved destructive actions, external communications, unvetted/paid dependencies, and unreviewed digest-only weakenings.
- **Run-unit and respawn pane cleanup:** `agent-ops clean` closes finished (`done`, `exited`, `stopped`) panes in a live run's unit worktree once the unit is merged or completed as read-only (with a clean worktree and no unmerged commits), and closes superseded respawn panes for the same unit. Active, blocked, unmerged, dirty, remote, and integrator worktrees stay held until the run ends or `--force` is passed.
- **Offload routing guard:** Citing a handoff ID (`h-…`) as provenance in a dispatch task no longer forces the dispatch to stay local; only tasks that read or act on local handoff files stay on this machine.

## Bounded leader context

Standing leaders read filtered lists and `garden/latest.md`. [Bounded leader context](docs/architecture/bounded-leader-context.md) records the rules.

Open **Decisions** in the web dashboard or terminal UI to browse all qualified pending owner decisions. See [Decision routing](docs/features/decision-routing.md#how-to-get-to-it) for review and response controls.

`agent-ops brief list` omits routine noise, collapses duplicates, and caps the default view at 25 items. `agent-ops decisions list` and `handoff list` omit resolved or retired records and use the same 25-item cap. `agent-ops events` omits routine kinds and caps the compact view at 50 events. Garden digests keep actionable briefs and findings. Each non-dry-run garden pass archives resolved briefs and aged routine records. A recent unacknowledged decision answer stays until it is acknowledged or aged. The pass flags aged open `decision` and `blocker` briefs. Open standing handoffs and `--after` dependencies stay. [Bounded leader context](docs/architecture/bounded-leader-context.md) records the keep rules. Leader rotation carries a prior handoff note under 4 KB.

## What Ops does not do

Ops does not replace a repository's `just ci`. It does not bypass Sprawl or Docs gates. It does not enable `agent-ops-tick.timer` until the owner does. [What Ops does not do](docs/architecture/ops-non-goals.md) lists those limits.

## Start an unattended run

From a project checkout with a plan file containing `## Units` (and optional `## Run policy`):

```sh
agent-ops start 8h "work the backlog" --plan docs/plans/run.md --tick
```

That declares the run, binds the calling session to `route`, loads the plan, and runs the first `agent-ops tick --wake` pass. Workers spawn into the division's `<prefix>:ao` Herdr workspace. Check progress with `agent-ops status` and wind down early with `agent-ops drain <id>`.

Three ways to enter:
- **Have a `plan.md`:** run `agent-ops start ... --plan <plan.md> --tick`.
- **Have an intake backlog:** use `run-intake-backlog` to emit `plan.md` (with `## Run policy` and `## Units`), then launch it.
- **Starting from raw ideas ("intake for intake"):** run `collect-requirements` first, or start a run whose skeleton unit has `mode: intake` to groom raw notes into `docs/intake/` before `plan` and `build` units run.

When you are available during a run: **push goes through `route`, pull goes to specialists**. Workers log blockers via `agent-ops need` and `tick` wakes `route` (so one session brings you prioritized decisions one at a time), while you can click directly into any `consult`, `intake`, or `review` pane in `<prefix>:ao` for deep back-and-forth.

## Check repository maintenance

Run `agent-ops maintenance run --repo ID --dry-run --json` to preview checks for a configured GitHub repository. The checks cover issues, upstream changes, dependencies, and CI. [Repository maintenance](docs/features/repository-maintenance.md) shows the config, stored reports, and acknowledgment commands.

## Verify a checkout

Run `just ci` with Git, just, uv, Bash, shfmt, ShellCheck, jq, Agent Practice Docs, and Agent Practice Sprawl on PATH. Run `just test` for the plugin suite. The GitHub `ci` workflow runs only by manual dispatch. Its `daily gate` job skips the test matrix when another `ci` run already started that UTC day or the last successful run tested the same commit. On a host with SimBox, `just ci-macos` runs the CI workflow's macOS `ci` job steps in the SimBox macOS guest; see `scripts/ci-macos.bash --help`.

## Install for one host

Run `./install.sh` or `just install` to install the CLI and register Agent Ops with each available host. Use `--host claude,codex` to select hosts, `--host all` to require all four, or `--host none` to install only the CLI. The supported hosts are Claude, Codex, Grok, and Antigravity (`agy`).

Each install uses a committed snapshot under `$XDG_DATA_HOME/agent-practices/host-providers/agent-practice-ops/<sha>`. The default data directory is `~/.local/share`. Rerun the installer to update the managed launcher in `~/.local/bin` and the selected host registrations. Use `--dry-run` to preview the operation.

An installer that requires a recorded full verification of the commit gets one from `agent-ops verify --full [--repo PATH]`. Run it in a clean checkout of that commit. It runs `just ci` in a scratch checkout, records the result, and prints it with the log path. It exits 0 on a pass, 1 on a failed check, and 2 when the tree is not clean or the result cannot satisfy the requirement, for example when another required host has not run it. It also exits 2 when combined with `--base`, `--candidate`, `--target`, `--run` or `--json`.

Use `--uninstall` to remove the launcher and the selected host registrations. Add `--skip-cli` to keep the launcher when changing host registrations.

If Codex 0.175.0 reports `plugin contents changed; hook approval required` in a terminal that was open during a verified reinstall, finish the turn and record any session-local watches and their restart commands. Use `/status` to get the session ID, exit Codex, then run `codex --no-daemon resume SESSION_ID` from the same project directory and account. Opening `/hooks` alone leaves the old thread's hook runtime unchanged.

For the standing `oversee` session, save open work, decision IDs, and watches with their restart commands in `~/.local/state/agent-ops/prompts/handoff-oversee.md`. From a separate terminal, run `agent-ops oversee --rotate --handoff-pane PANE --kind codex` with the old leader's Herdr pane ID. For a division leader, put the division name after `oversee` and use `handoff-ovr-SHORT.md`. Agent Ops waits for the leader to finish its turn and checks that the handoff belongs to that pane's current session. It starts the replacement with the handoff and closes the old pane after startup succeeds.

An app-server client with a connection to the running server can refresh the same thread after a verified reinstall. Send `config/batchWrite` with `{"edits":[],"reloadUserConfig":true}` on that connection. This reloads persisted approvals without writing new ones.

The optional T0 timer runs every 30 seconds. It queues each active run and the finished build dispatches in separate services, then continues with maintenance.

An install that updates the `agent-ops` command also moves existing managed user unit links to the new snapshot and restarts a running dashboard. To refresh the links alone, run `./install.sh --systemd`. The command uses the snapshot selected by the installed `agent-ops` link, preserves enabled timers and local drop-ins, and runs `systemctl --user daemon-reload`. If the reload fails, the links already point to the installed snapshot. Fix the reported error and rerun the command to finish the refresh.

Revisions before the workshop cleanup migration use `agent-ops-cleanup.timer` for the daily 04:40 pass. On those revisions, `./install.sh --cleanup-timer` links the unit. To start it and enable it at login, run `systemctl --user enable --now agent-ops-cleanup.timer`.

When upgrading to a revision with the workshop cleanup timers, add `--systemd` to the install command. Use `./install.sh --cleanup-timer` to refresh systemd units from an already installed revision. The installer stops and masks the daily timer before starting either replacement. It saves the daily timer and its prior active state and keeps the service, drop-ins, and enablement links. If daily cleanup is running, let it finish and retry. An active daily timer or active managed workshop starts both replacements. The replacements inherit any persistent or runtime enablement from the daily timer.

`agent-ops-light-clean.timer` runs every five minutes. `agent-ops-deep-clean.timer` runs every thirty minutes. Both add a random delay of up to thirty seconds, skip missed runs, and can run while the tick timer is paused. See [Preview and apply bounded Agent Ops cleanup](docs/features/deterministic-cleanup.md) for what each pass does.

To roll back from a migrated revision, use the installer from that revision and run `./install.sh --host none --systemd --revision <previous-commit>`. To remove just the two cleanup tiers and keep the installed CLI revision, run `./install.sh --uninstall --cleanup-timer` from the same checkout. Both paths remove the managed replacement units and restore the saved daily timer if present. If a cleanup service is running, let it finish and retry.

Link the repository maintenance units from the installed Agent Ops snapshot, then enable the timer.

```sh
./install.sh --maintenance-timer
systemctl --user enable --now agent-ops-maintenance.timer
```

To remove the schedule and its unit links, disable the timer first. Keep the installed CLI with `--skip-cli`.

```sh
systemctl --user disable --now agent-ops-maintenance.timer
./install.sh --maintenance-timer --uninstall --skip-cli
```

To set up the optional dispatcher timer for the first time, install Agent Ops from this checkout, then link the units and enable the timer.

```sh
snap="$HOME/.local/share/agent-practices/host-providers/agent-practice-ops/$(git rev-parse HEAD)"
systemctl --user link "$snap/plugin/systemd/agent-ops-tick.service" \
  "$snap/plugin/systemd/agent-ops-tick.timer" \
  "$snap/plugin/systemd/agent-ops-tick-run@.service" \
  "$snap/plugin/systemd/agent-ops-tick-dispatches.service"
systemctl --user daemon-reload
systemctl --user enable --now agent-ops-tick.timer
```

On a machine with the old plugin installed, remove that plugin before you install Agent Ops. Grok registers the skills and runs the native hook file. Keep the existing `[compat.claude]` setting `hooks = false` on those machines. Reload Grok hooks or start a new Grok session.

`./install.sh --host codex` verifies the committed provider and installs the hooks and skills in separate content-versioned bundles. It keeps prior hook roots available to open sessions and reuses unchanged bundles. From the current installer, run `./install.sh --host codex --revision REVISION` to select an earlier committed release. Refresh the systemd links after changing the provider if you use the timers.

`agent-ops codex-hook-incidents` scans live Codex panes in Herdr. Supply `--events PATH` with a Codex app-server JSONL capture to include the plugin and hook source. For an idle embedded TUI, `agent-ops codex-hook-incidents --resume-pane PANE` prints the command to resume its saved transcript in the same pane.

## Project records

- [Agent Ops architecture](docs/architecture/README.md)
- [Current state](docs/context/current-state.md)
- [Agent Ops operator flows](docs/features/README.md)
- [General staff, multi-repo divisions, and standing oversight ADR](docs/adr/0004-general-staff-divisions-and-standing-oversee.md)
- [Agent hierarchy, T0 dispatcher, and tiering ADR](docs/adr/0003-agent-hierarchy-t0-dispatcher-and-tiering.md)
- [Decision to split Agent Runs into seven modules](docs/adr/0002-split-agent-runs-into-seven-modules.md)
- [Module, stop-rule, and interaction-boundary diagrams](docs/diagrams/README.md)
- [Interaction-boundary wake gaps and overlap audit](docs/plans/2026-12-15-interaction-boundary-wake-gaps.md)
