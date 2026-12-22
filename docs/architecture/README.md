---
kind: architecture
status: built
date: 2026-12-12
last_verified: 2026-12-12
---

# Agent Ops architecture

These notes describe how Agent Practice Ops sits in the Agent Practice suite, how it keeps standing-leader context bounded, and which jobs it leaves to other tools.

## Agent Index

- **Kind:** architecture
- **Status:** built
- **Last verified:** 2026-12-12
- **Read when:** learning how Ops uses Herdr, quota-select, Builds, Sprawl, Docs, and suite-doctor, or how garden pruning keeps leader context small.
- **Search terms:** suite integration, Herdr labels, quota-select, folder trust, wait-for-cpu, garden prune, context filtering, non-goals.

## Architecture notes

| Note | What it explains |
| --- | --- |
| [Suite integration](suite-integration.md) | How Ops uses Herdr workspaces, quota-select routing, Claude and Codex folder-trust pre-approval, Builds PreToolUse guards, Sprawl and Docs checks, and suite-doctor. |
| [Bounded leader context](bounded-leader-context.md) | How brief, decision, handoff, event, and garden views filter noise, and how `agent-ops garden` archives aged records. |
| [Owner-question coverage](owner-question-coverage.md) | Draft design for qualifying and presenting owner questions across managed harnesses. |
| [What Ops does not do](ops-non-goals.md) | Why Ops leaves repo-local `just ci`, Sprawl and Docs gates, and first-time tick-timer enablement to the owner. |

Operator walkthroughs live in [the feature map](../features/README.md). The command reference is [plugin/README.md](../../plugin/README.md).
