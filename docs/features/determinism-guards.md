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

## Garden determinism patterns

The Garden digest audits session transcripts for turns that an LLM spent on work
a script could do. It reports these patterns:

- `info-only-completion-wake`: an overseer turn that only read or acknowledged a
  completion wake. A turn counts only when every notice its wake prompt lists is
  an `[info]` brief or a merge outcome, such as `gate: pass` or `outcome=merged`.
  A list with any other notice, or with unseen `+N more` notices, does not count.
  A prompt longer than the 400-character transcript cap counts as unknown, so it
  never counts.
- `short-readonly-survey`: a worker dispatch of 1 to 3 turns that ran only
  read-only commands.
- `mechanical-brief-turns`, `mechanical-branch-delete-turns` and
  `mechanical-sprawl-grant-turns`: turns that only filed briefs, deleted merged
  branches or ran sprawl grant checks.

Quiet results no longer wake the desk, as described in the desk-sleep feature, so
the first pattern should fall toward zero.

## Gotchas

- Claude is the only fully covered host. Codex's direct `request_user_input`
  call has a guard adapter. It requires exactly one
  `questions[].id = "agent-ops-decision:<id>"` value and uses the
  `owner_question_codex` key, which defaults to `observe`. Codex remains listed
  as uncovered until an isolated host harness proves PreToolUse runs, a denial prevents rendering, and the hidden ID stays off screen.
- Codex's async and presenter-routed question calls cannot carry that hidden
  ID. They use the `owner_question_route` key, which defaults to `observe`, and
  direct the caller to route a current decision through an authorized
  presenter. agy's `ask_question` rejects extra fields, so it follows the same
  routed path through the `hooks.json` at the plugin root. Both hosts stay
  listed as uncovered.
- Grok 2.0.25 sends `questions[].id` to the hook, but no test shows it stays off
  screen, so the guard does not accept it. Dispatched workers use
  `owner_question_grok`, which defaults to `observe`. Grok leaders and staff
  use the `owner_question_route` path. Grok stays listed as uncovered.
- A dispatched worker is refused in enforce mode and files a decision brief for
  its lead. Observe mode records a `guard-would-deny` event and allows the call.
  Interactive dispatch tabs, owner chats and independent sessions are exempt.
- `--new` and `--all` skip uncovered ready-work checks, print why, and exit 1.
- Cleanup refuses, changing nothing, for a remote record, a busy lock, a dirty
  worktree, HEAD past its base commit, a live agent, a live process or pane cwd
  inside, or a pane with an agent or child command. A rerun on a reaped record
  exits 0. Workers may run it; the live-agent check stops a worker from removing
  its own dispatch.
- `[guards]` in `~/.config/agent-ops/config.toml` sets `owner_question`,
  `owner_question_codex`, `owner_question_grok`, `owner_question_route` and
  `ready_ack` to `enforce`, `observe` or `off`. The owner-question guard starts
  in `enforce` mode. The Codex, Grok and routed keys start in `observe` mode.
  Refusals log `guard-deny`, observe mode logs `guard-would-deny`, and unreadable
  stores or git failures log `guard-error`. Only enforce mode blocks the call.
  The garden counts each per division.

Tests: `plugin/tests/test_guards.py`, `plugin/tests/test_dispatch_cleanup.py`.
