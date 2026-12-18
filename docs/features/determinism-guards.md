---
kind: feature
status: active
date: 2026-12-18
last_verified: 2026-12-18
actors: [human, llm]
surfaces: [cli, hook]
---

# Determinism guards

Agent Ops now enforces three rules in code that agents used to skip. A Claude
leader cannot ask the owner a question until `agent-ops decisions qualify`
records it as owner-required under an owner-tier class. A leader cannot
acknowledge a ready-work check until it cites the dispatches it launched or an
exact-file hold for every listed item. `agent-ops dispatch-cleanup` removes one
untouched dispatch worktree without `--force`. The garden counts every refusal.
Design: [the determinism-guards plan](../plans/2026-12-18-determinism-guards.md).

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-18
- **Read when:** an owner question, a ready-work `handoff ack` or a dispatch cleanup is refused, or when changing `[guards]` modes.
- **Search terms:** determinism guards, AskUserQuestion guard, agent-ops-decision, metadata.source, ready-work ack, --dispatched, --hold, dispatch-cleanup, guard-deny, guard-would-deny, guard-error.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.owner-question-guard` | Ask the owner only with a qualified owner-tier decision ID. | llm | hook |
| `feat.ready-ack-evidence` | Acknowledge a ready-work check with `--dispatched` or `--hold` evidence. | llm | cli |
| `feat.dispatch-cleanup` | Preview, then remove, one untouched dispatch worktree. | human, llm | cli |

## How to get to it

The owner-question guard runs in the Agent Ops PreToolUse hook. The ready-work
guard runs inside `agent-ops handoff ack`. Cleanup is
`agent-ops dispatch-cleanup DISPATCH_ID [--apply] [--json]`.

## Driving it

1. **Ask the owner.** Run `agent-ops decisions qualify <id> --disposition owner-required --class <owner-tier class> ...`.
   Then call `AskUserQuestion` with `metadata.source = "agent-ops-decision:<id>"`.
   The owner never sees that field; no visible text carries the ID. The class
   must be an owner-tier row in `plugin/config/approval-authority.toml`.
2. **Acknowledge a ready-work check.** Run `agent-ops handoff ack ID --dispatched D1 --hold MH1`.
   Each item must be named by a cited active dispatch of the division, in its
   prompt file or launch record. Or it must be listed under `items:` in a cited
   open hold keyed to an active dispatch, whose `files:` line lists only files
   that dispatch changes. The check's `ready-work:<division>:<fingerprint>` key
   on an open decision brief or hold still covers the whole check.
3. **Remove an untouched worktree.** Run `agent-ops dispatch-cleanup ID` to
   preview, then add `--apply`. It closes idle panes inside the worktree,
   removes the worktree and branch without `--force`, and marks the record `reaped`.

## Gotchas

- Only Claude is covered. Codex, Grok and agy question tools pass until an
  isolated harness proves the host emits PreToolUse, honors the deny and offers
  a hidden field. The garden notes this whenever it reports guard events.
- Dispatched workers are always refused; they file a decision brief. Interactive
  dispatch tabs, owner chats and independent sessions are exempt.
- `--new` and `--all` skip uncovered ready-work checks, print why, and exit 1.
- Cleanup refuses, changing nothing, for a remote record, a busy lock, a dirty
  worktree, HEAD past its base commit, a live agent, a live process or pane cwd
  inside, or a pane with an agent or child command. A rerun on a reaped record
  exits 0. Workers may run it; the live-agent check stops a worker from removing
  its own dispatch.
- `[guards]` in `~/.config/agent-ops/config.toml` sets `owner_question` and
  `ready_ack` to `enforce` (default), `observe` or `off`. Refusals log
  `guard-deny`, observe logs `guard-would-deny`, and unreadable stores or git
  failures log `guard-error` and refuse. The garden counts each per division.

Tests: `plugin/tests/test_guards.py`, `plugin/tests/test_dispatch_cleanup.py`.
