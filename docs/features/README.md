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

Coverage is partial. The table covers the nine workflows below. For other commands, including claims,
release and garden, the
[command reference](../../plugin/README.md) lists the available operations.

| Feature | Operator task | Actors | Surfaces |
| --- | --- | --- | --- |
| [Decision routing](decision-routing.md) | Review a question, recover delivery, and record acknowledgment. | human, llm | cli, tui |
| [Leader rotation](leader-rotation.md) | Replace a standing leader after its checkpoint. | human, llm | cli, tui, hook |
| [Codex hook recovery](codex-hook-recovery.md) | Recover an open Codex thread after a verified rollout. | human, llm | cli, tui, hook |
| [Standing handoffs](standing-handoffs.md) | Deliver a build order and track linked runs to completion. | human, llm | cli, tui |
| [Worker run reconciliation](worker-run-reconciliation.md) | Check whether finished work has landed and the run has closed. | human, llm | cli, hook |
| [Subdirectory dispatch](subdirectory-dispatch.md) | Start a build or investigation in the division that owns a directory. | human, llm | cli |
| [Worker run creation](worker-run-creation.md) | Declare a deadline and load a unit plan. | human, llm | cli |
| [Installer smoke](installer-smoke.md) | Replay installation and refusal cases in temporary host configurations. | human, llm | cli |
| [Codex worker selection](codex-worker-selection.md) | Select Codex until a cutoff and inspect a held launch. | human, llm | cli |

Run the [verification skill](../../.agents/skills/verify-app/SKILL.md) for isolated commands and the feature-to-source map.
