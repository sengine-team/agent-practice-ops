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

Coverage is partial. The table covers the sixteen workflows below. For other commands, including claims
and release, the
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
| [Protected verification inputs](protected-verification-inputs.md) | Require exact plan approval before modifying verification configs or hooks. | human, llm | cli, hook |
| [Installer smoke](installer-smoke.md) | Replay unified `./install.sh` host selection, uninstall, and refusal cases in temporary host configurations. | human, llm | cli |
| [Codex worker selection](codex-worker-selection.md) | Select Codex until a cutoff, override with explicit `--kind`, and inspect a held launch. | human, llm | cli |
| [Grok startup and dispatch](grok-startup-and-dispatch.md) | Auto-confirm Grok directory trust once and verify initial dispatch delivery. | llm | cli, tui |
| [Standing-desk isolation](standing-desk-isolation.md) | Detach inherited run and session env bindings on standing leader desks. | human, llm | cli |
| [Receipt-based clean](receipt-based-clean.md) | Require a deterministic completion receipt before closing dispatched worker panes unless `--force` is passed. | human, llm | cli, tui |
| [Build-review-land pipeline](build-review-land-pipeline.md) | Deterministically drive build -> verify clean commit -> review -> fast-forward merge with explicit `--push`. | human, llm | cli |
| [Token and cache-efficiency telemetry](token-cache-telemetry.md) | Parse four-host transcripts, flag low-cache-hit outliers, and report grouped usage in `usage` and `garden`. | human, llm | cli, hook |
| [Pre-brief audit](prebrief-audit.md) | Check Sprawl and test-audit before a completion brief. | human, llm | cli, hook |

Run the [verification skill](../../.agents/skills/verify-app/SKILL.md) for isolated commands and the feature-to-source map.
