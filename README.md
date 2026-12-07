---
kind: reference
status: active
last_verified: 2026-12-07
---

# Agent Practice Runs

Agent Practice Runs sets deadlines and agent caps for automatic runs and records progress through Claude Code, Codex, Grok, and Antigravity (`agy`) hooks. The plugin ID and command are both `agent-runs`. See the [plugin reference](plugin/README.md) for commands, hook events, and state.

## Verify a checkout

Run `just ci` with Git, just, uv, Bash, shfmt, ShellCheck, jq, Agent Practice Docs, and Agent Practice Sprawl on PATH. Run `just test` for the plugin suite.

## Install for one host

From a committed checkout, run `./install.sh claude`, `./install.sh codex`, `./install.sh grok`, or `./install.sh agy`. Each installs from the same revision under `~/.local/share/agent-practices/host-providers/agent-practice-runs/` and links the command into `~/.local/bin`. If a different revision already owns the command, move that link aside and remove the previous marketplace registration before selecting the new snapshot.

To enable the optional periodic T0 dispatcher timer (`agent-runs tick --wake` every 2 minutes), link and enable the snapshot's `systemd --user` units:

```sh
snap="$HOME/.local/share/agent-practices/host-providers/agent-practice-runs/$(git rev-parse HEAD)"
systemctl --user link "$snap/plugin/systemd/agent-runs-tick.service" "$snap/plugin/systemd/agent-runs-tick.timer"
systemctl --user enable --now agent-runs-tick.timer
```

On a machine with the old plugin installed, follow the [migration plan](docs/plans/2026-12-03-extract-agent-runs.md#switch-over-after-approval). Codex requests approval for the new provider's hooks. Grok registers the skills and runs the native hook file. Keep the existing `[compat.claude]` setting `hooks = false` on those machines. Reload Grok hooks or start a new Grok session.

## Project records

- [Agent hierarchy, T0 dispatcher, and tiering ADR](docs/adr/0003-agent-hierarchy-t0-dispatcher-and-tiering.md)
- [T0 dispatcher and backlog-refill plan](docs/plans/2026-12-06-t0-dispatcher-and-backlog-refill.md)
- [Phase 2b migration plan](docs/plans/2026-12-03-extract-agent-runs.md)
- [Module decision and dated ceiling sign-off](docs/adr/0002-split-agent-runs-into-seven-modules.md)
- [Module redesign plan](docs/plans/2026-11-25-agent-runs-redesign.md)
- [Module and stop-rule diagrams](docs/diagrams/README.md)
- [Remote workers feature request](docs/feature-requests/2026-12-03-agent-runs-remote-workers.md)
