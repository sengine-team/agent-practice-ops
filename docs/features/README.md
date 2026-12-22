---
kind: process
status: active
date: 2026-12-10
last_verified: 2026-12-16
---

# Agent Ops operator flows

Use this map to find operator instructions and verification evidence for Agent Ops.

## Agent Index

- **Kind:** process
- **Status:** active
- **Last verified:** 2026-12-16
- **Read when:** operating or verifying an Agent Ops workflow.
- **Search terms:** Agent Ops features, operator flows, verification.

## Coverage

For commands outside the workflows below, including claims and release, the
[command reference](../../plugin/README.md) lists the available operations. The
[architecture notes](../architecture/README.md) explain suite integration, bounded leader context, and Ops non-goals.

| Feature | Operator task | Actors | Surfaces |
| --- | --- | --- | --- |
| [Decision routing](decision-routing.md) | Review a question, recover delivery, and record acknowledgment. | human, llm | cli, tui |
| [Desk sleep and wake](desk-sleep.md) | Sleep idle division desks and start them when work arrives. | human, llm | cli, systemd |
| [Leader rotation](leader-rotation.md) | Replace a standing leader after its checkpoint. | human, llm | cli, tui, hook |
| [Codex hook recovery](codex-hook-recovery.md) | Recover an open Codex thread after a verified rollout. | human, llm | cli, tui, hook |
| [Standing handoffs](standing-handoffs.md) | Deliver a build order and track linked runs to completion. | human, llm | cli, tui |
| [Worker run reconciliation](worker-run-reconciliation.md) | Check whether finished work has landed and the run has closed. | human, llm | cli, hook |
| [Subdirectory dispatch](subdirectory-dispatch.md) | Start a build or investigation in the division that owns a directory. | human, llm | cli |
| [Offload dispatch](offload-dispatch.md) | Estimate a dispatch workload, list portable offload hosts, sync warm clones, and send a worker to a named host, to `auto`, or by `default_machine`. | human, llm | cli |
| [Dispatch admission queue](dispatch-admission-queue.md) | Admit a worker when RAM covers the worker and the free-memory floor, or offload or queue the request. | human, llm | cli |
| [Merge holds](merge-holds.md) | Hold a dispatch, run or unit merge for owner or lead review, release it, and stop merges that a live `~/.config` symlink would expose. | human, llm | cli |
| [Division pause](division-pause.md) | Pause or resume a division so the tick leaves its runs, handoffs, reminders, queued dispatches and finished dispatches alone. | human, llm | cli |
| [Consolidation preview](consolidation-preview.md) | Preview duplicate briefs and handoffs, apply eligible groups and undo a receipt. | human, llm | cli |
| [Worker run creation](worker-run-creation.md) | Declare a deadline and load a unit plan. | human, llm | cli |
| [Protected verification inputs](protected-verification-inputs.md) | Require exact plan approval before modifying verification configs or hooks. | human, llm | cli, hook |
| [Installer smoke](installer-smoke.md) | Replay unified `./install.sh` host selection, uninstall, and refusal cases in temporary host configurations. | human, llm | cli |
| [Codex worker selection](codex-worker-selection.md) | Select Codex until a cutoff, override with explicit `--kind`, and inspect a held launch. | human, llm | cli |
| [Grok startup and dispatch](grok-startup-and-dispatch.md) | Auto-confirm Grok directory trust once and verify initial dispatch delivery. | llm | cli, tui |
| [Standing-desk isolation](standing-desk-isolation.md) | Detach inherited run and session env bindings on standing leader desks. | human, llm | cli |
| [Receipt-based clean](receipt-based-clean.md) | Require a deterministic completion receipt before closing dispatched worker panes unless `--force` is passed. | human, llm | cli, tui |
| [Build-review-land pipeline](build-review-land-pipeline.md) | Build, verify a clean commit, review and fast-forward merge. Eligible branches publish automatically to `origin`. | human, llm | cli |
| [Token and cache-efficiency telemetry](token-cache-telemetry.md) | Parse four-host transcripts, flag low-cache-hit outliers, and report grouped usage in `usage` and `garden`. | human, llm | cli, hook |
| [Pre-brief audit](prebrief-audit.md) | Check Sprawl and test-audit before a completion brief. | human, llm | cli, hook |
| [Suite integration](suite-integration.md) | Dispatch through Herdr and quota-select, then read Sprawl and Docs findings from garden. | human, llm | cli, hook |
| [Folder-trust pre-approval](folder-trust-preapproval.md) | Write Claude and Codex workspace trust before a worker starts. | human, llm | cli |
| [Plugin scoping](plugin-scoping.md) | Scope a local Claude or Codex worker to a coarse capability profile. | human, llm | cli |
| [Bounded leader context](bounded-leader-context.md) | Read filtered leader lists and garden digests, and preview garden upkeep. | human, llm | cli |
| [Deterministic cleanup](deterministic-cleanup.md) | Preview and apply bounded state, tmp, worktree, and optional host-session cleanup. | human, llm | cli |
| [Host clean](host-clean.md) | Clean one host from that host: its merged offload workspaces, warm-clone branches, dead panes, tmp, and scratch. | human, llm | cli |
| [Incomplete plan units](plan-unit-incomplete.md) | Find ready units without a worker and escalate to Oversee after 30 minutes. | human, llm | cli, systemd |
| [Determinism guards](determinism-guards.md) | Qualify an owner question, cite evidence when acknowledging a ready-work check, and remove one untouched dispatch worktree. | human, llm | cli, hook |
| [Agent Ops message](agent-ops-message.md) | Send a follow-up or wake without raw pane prompts, hold idle-only delivery, and escalate stale receipts. | human, llm | cli, hook |
| [Repository maintenance](repository-maintenance.md) | Check configured repositories and acknowledge a finding by revision. | human | cli, systemd |
| [Recipe runner](recipe-runner.md) | Queue an allowlisted `just` recipe or fast-forward push, run it from the tick with no worker pane, and escalate a failure into a build dispatch. | human, llm | cli |

Run the [verification skill](../../.agents/skills/verify-app/SKILL.md) for isolated commands and the feature-to-source map.
