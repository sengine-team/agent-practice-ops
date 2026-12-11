---
kind: reference
status: active
last_verified: 2026-12-07
---

# Agent Practice Ops

Agent Practice Ops sets deadlines and agent caps for automatic runs and records progress through Claude Code, Codex, Grok, and Antigravity (`agy`) hooks. The plugin ID and command are both `agent-ops`. See the [plugin reference](plugin/README.md) for commands, hook events, and state.

## Start an unattended run

From a project checkout with a plan file containing `## Units` (and optional `## Run policy`):

```sh
agent-ops start 8h "work the backlog" --plan docs/plans/run.md --tick
```

That declares the run, binds the calling session to `route`, loads the plan, and runs the first `agent-ops tick --wake` pass. Workers spawn into the project's dedicated `agent-ops:<project>` `herdr` workspace. Check progress with `agent-ops status` and wind down early with `agent-ops drain <id>`.

Three ways to enter:
- **Have a `plan.md`:** run `agent-ops start ... --plan <plan.md> --tick`.
- **Have an intake backlog:** use `run-intake-backlog` to emit `plan.md` (with `## Run policy` and `## Units`), then launch it.
- **Starting from raw ideas ("intake for intake"):** run `collect-requirements` first, or start a run whose skeleton unit has `mode: intake` to groom raw notes into `docs/intake/` before `plan` and `build` units run.

When you are available during a run: **push goes through `route`, pull goes to specialists**. Workers log blockers via `agent-ops need` and `tick` wakes `route` (so one session brings you prioritized decisions one at a time), while you can click directly into any `consult`, `intake`, or `review` pane in `agent-ops:<project>` for deep back-and-forth.

## Verify a checkout

Run `just ci` with Git, just, uv, Bash, shfmt, ShellCheck, jq, Agent Practice Docs, and Agent Practice Sprawl on PATH. Run `just test` for the plugin suite.

## Install for one host

Run `./install.sh` or `just install` to install the CLI and register Agent Ops with each available host. Use `--host claude,codex` to select hosts, `--host all` to require all four, or `--host none` to install only the CLI. The supported hosts are Claude, Codex, Grok, and Antigravity (`agy`).

Each install uses a committed snapshot under `$XDG_DATA_HOME/agent-practices/host-providers/agent-practice-ops/<sha>`. The default data directory is `~/.local/share`. Rerun the installer to update the managed launcher in `~/.local/bin` and the selected host registrations. Use `--dry-run` to preview the operation.

Use `--uninstall` to remove the launcher and the selected host registrations. Add `--skip-cli` to keep the launcher when changing host registrations.

If Codex 0.175.0 reports `plugin contents changed; hook approval required` in a terminal that was open during a verified reinstall, finish the turn and record any session-local watches and their restart commands. Use `/status` to get the session ID, exit Codex, then run `codex --no-daemon resume SESSION_ID` from the same project directory and account. Opening `/hooks` alone leaves the old thread's hook runtime unchanged.

For the standing `oversee` session, save open work, decision IDs, and watches with their restart commands in `~/.local/state/agent-ops/prompts/handoff-oversee.md`. From a separate terminal, run `agent-ops oversee --rotate --handoff-pane PANE --kind codex` with the old leader's Herdr pane ID. For a division leader, put the division name after `oversee` and use `handoff-ovr-SHORT.md`. Agent Ops waits for the leader to finish its turn and checks that the handoff belongs to that pane's current session. It starts the replacement with the handoff and closes the old pane after startup succeeds.

An app-server client with a connection to the running server can refresh the same thread after a verified reinstall. Send `config/batchWrite` with `{"edits":[],"reloadUserConfig":true}` on that connection. This reloads persisted approvals without writing new ones.

The optional T0 timer runs every two minutes. It queues each active run and the finished build dispatches in separate services, then continues with maintenance.

After updating Agent Ops for your host, run `./install.sh --systemd` to refresh existing managed user unit links. The command uses the snapshot selected by the installed `agent-ops` link, preserves enabled timers and local drop-ins, and runs `systemctl --user daemon-reload`. If the reload fails, the links already point to the installed snapshot. Fix the reported error and rerun the command to finish the refresh.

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

On a machine with the old plugin installed, follow the [migration plan](docs/plans/2026-12-03-extract-agent-runs.md#switch-over-after-approval). Grok registers the skills and runs the native hook file. Keep the existing `[compat.claude]` setting `hooks = false` on those machines. Reload Grok hooks or start a new Grok session.

`./install.sh --host codex` verifies the committed provider and installs the hooks and skills in separate content-versioned bundles. It keeps prior hook roots available to open sessions and reuses unchanged bundles. From the current installer, run `./install.sh --host codex --revision REVISION` to select an earlier committed release. Refresh the systemd links after changing the provider if you use the timers.

`agent-ops codex-hook-incidents` scans live Codex panes in Herdr. Supply `--events PATH` with a Codex app-server JSONL capture to include the plugin and hook source. For an idle embedded TUI, `agent-ops codex-hook-incidents --resume-pane PANE` prints the command to resume its saved transcript in the same pane.

## Project records

- [Agent Ops operator flows](docs/features/README.md)
- [General staff, multi-repo divisions, and standing oversight ADR](docs/adr/0004-general-staff-divisions-and-standing-oversee.md)
- [Agent hierarchy, T0 dispatcher, and tiering ADR](docs/adr/0003-agent-hierarchy-t0-dispatcher-and-tiering.md)
- [T0 dispatcher and backlog-refill plan](docs/plans/2026-12-06-t0-dispatcher-and-backlog-refill.md)
- [Legion worker plan and proof](docs/plans/2026-12-10-legion-workers.md)
- [Phase 2b migration plan](docs/plans/2026-12-03-extract-agent-runs.md)
- [Module decision and dated ceiling sign-off](docs/adr/0002-split-agent-runs-into-seven-modules.md)
- [Module redesign plan](docs/plans/2026-11-25-agent-runs-redesign.md)
- [Module and stop-rule diagrams](docs/diagrams/README.md)
- [Remote workers feature request](docs/feature-requests/2026-12-03-agent-runs-remote-workers.md)
