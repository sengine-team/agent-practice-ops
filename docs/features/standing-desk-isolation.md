---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli]
---

# Isolate standing-desk run and session bindings

Detach inherited run and host session environment variables when running `agent-ops` commands from a standing leader desk while keeping worker identity and owner-only guards intact.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Read when:** running Agent Ops CLI commands from `oversee` or `<short>:ovr`, or debugging inherited `AGENT_RUNS_RUN_ID` bindings.
- **Search terms:** standing desk, env isolation, AGENT_RUNS_RUN_ID, oversee workspace, standing_desk.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.detach-standing-desk-env` | Clear inherited run and host session env vars during CLI execution on standing desks. | human, llm | cli |
| `feat.preserve-worker-bindings` | Keep run and session bindings intact for workers and owner-only reset guards. | llm | cli |

## How to get to it

Run `agent-ops` commands inside a Herdr standing leader workspace (`oversee` or `<short>:ovr`). Isolation runs automatically in `agent_ops.cli` through `standing_desk.detached_bindings`.

## Driving it

1. When `HERDR_ENV=1` and `HERDR_WORKSPACE_ID` resolves to an oversee or `<short>:ovr` workspace label within a 1-second lookup timeout, Agent Ops temporarily removes `AGENT_RUNS_RUN_ID` and host session environment variables for the command, then restores them on exit.
2. Commands run from worker panes carrying `AGENT_OPS_DISPATCH_ID`, `AGENT_OPS_INTERACTIVE`, or `AGENT_RUNS_UNIT` skip workspace lookup and keep their bindings unchanged.
3. Non-leader workspaces keep their inherited bindings unchanged.
4. Owner-only commands such as `agent-ops integrator --reset` keep the calling agent identity so agent sessions cannot bypass owner checks.

## Gotchas

Standing-desk isolation only detaches inherited environment bindings for the duration of the CLI invocation; it does not modify the calling shell environment or end any run.

## Verification

- Commit `48c0e43` added standing-desk environment isolation while preserving worker identity and the owner-only reset guard.
- Isolated CLI and Herdr lookup replays passed in `plugin/tests/test_standing_desk.py`.
