---
kind: architecture
status: built
date: 2026-12-12
last_verified: 2026-12-12
---

# What Agent Practice Ops deliberately does not do

Ops coordinates agent work. It does not replace the repository gate, skip Sprawl or Docs checks, or turn on the global tick timer without the owner.

## Agent Index

- **Kind:** architecture
- **Status:** built
- **Last verified:** 2026-12-12
- **Read when:** deciding whether a missing gate, a skipped check, or an inactive timer is an Ops bug or an owner step.
- **Search terms:** just ci, Sprawl gate, Docs gate, tick timer, owner approval, non-goals.

## Ops does not replace repo-local just ci

A build worker is told to verify with the repository's `just ci`, or with that repo's tests when no `ci` recipe exists. The worker commits on its dispatch branch. Deterministic integration may merge a clean branch later. Integration does not invent a substitute gate.

This repository's `just ci` is lint, typecheck, pytest, installer smoke, Remote workspace tests, `agent-practice-docs check --strict`, and `agent-practice-sprawl check --strict --no-update`. Other repositories keep their own recipes. Ops records a gate result in a completion brief. It does not treat a passing Ops hook as proof that the repo gate passed.

Agent Practice Builds may deny a raw test command and point the agent at `just test` or `just ci`. That reminder still leaves the repository recipe as the gate.

## Ops does not bypass Sprawl or Docs gates

Garden runs the installed Sprawl and Docs commands. `agent-ops check-worker` runs Sprawl and test-audit. Neither command rewrites those tools' configs or baselines to make a finding disappear. A missing Sprawl command fails the pre-brief audit when Sprawl config is present. A failed Docs check is a garden finding.

Scoped Sprawl approval grants let a managed worker apply an already recorded budget or redesign decision. They do not turn Sprawl off. Independent sessions still need the owner for those approvals. Spending, production releases, destructive actions, and external communications still need separate owner approval.

## Ops does not auto-enable the global tick without owner approval

The optional dispatcher timer, named T0 in Agent Ops, is a user systemd unit. `./install.sh` installs the CLI and host registrations. `./install.sh --systemd` refreshes managed user units. First-time enablement of the tick timer requires the owner's action.

First-time setup is a separate owner step: link the tick units, reload the user systemd manager, and run `systemctl --user enable --now agent-ops-tick.timer`. `start-project-run` tells the operator to report when that timer is not active. A run started with both `--plan` and `--tick` can still dispatch once from the calling session. The 30-second global pass waits until the owner enables the timer.

Cleanup can run while the tick timer stays paused. Before the workshop cleanup migration, operators can enable the daily timer independently. On revisions with the migration, the installer starts both replacements if the managed `agent-ops-workshop.target` or the daily timer was active. It also carries forward any independent enablement from the daily timer. See the [install instructions](../../README.md#install-for-one-host) for upgrade and rollback.

## Related non-goals already enforced elsewhere

Every stuck rule starts in observe mode. Only the owner switches a rule to enforce. No hook sets `failClosed`. Release, tag, and publish stay blocked unless a release worker received the exact grants the owner named.

## Related records

- [Suite integration](suite-integration.md)
- [Install for one host](../../README.md#install-for-one-host)
- [Pre-brief audit](../features/prebrief-audit.md)
- [Protected verification inputs](../features/protected-verification-inputs.md)
