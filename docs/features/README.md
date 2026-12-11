---
kind: process
status: active
date: 2026-12-10
last_verified: 2026-12-11
---

# Agent Ops operator flows

Use this map to find operator instructions and verification evidence for Agent Ops.

## Agent Index

- **Kind:** process
- **Status:** active
- **Last verified:** 2026-12-11
- **Read when:** operating or verifying an Agent Ops workflow.
- **Search terms:** Agent Ops features, operator flows, verification.

## Coverage

Coverage is partial. The table lists verified operator flows. The
[command reference](../../plugin/README.md) covers other commands.

| Feature | Operator task | Actors | Surfaces |
| --- | --- | --- | --- |
| [Decision routing](decision-routing.md) | Review a question, recover delivery, and record acknowledgment. | human, llm | cli, tui |
| [Leader rotation](leader-rotation.md) | Replace a standing leader after its checkpoint. | human, llm | cli, tui, hook |
| [Codex hook recovery](codex-hook-recovery.md) | Recover an open Codex thread after a verified rollout. | human, llm | cli, tui, hook |
| [Standing handoffs](standing-handoffs.md) | Deliver a build order and track linked runs to completion. | human, llm | cli, tui |
| [Worker run reconciliation](worker-run-reconciliation.md) | Check whether finished work has landed and the run has closed. | human, llm | cli, hook |
| [Build dispatch from a repository subdirectory](../../plugin/README.md#build-dispatch-from-a-repository-subdirectory) | Start an isolated build in the division assigned to the subdirectory. | human, llm | cli |
