---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-12
actors: [human, llm]
surfaces: [cli, hook]
---

# Send follow-ups and wakes with agent-ops message

Use `agent-ops message` to reach a worker, a peer, or `oversee` without typing into a live pane. The command picks WalkyTalky, an idle prompt, a brief, or a durable inbox receipt from the target and `--kind`.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-12
- **Read when:** sending a follow-up or wake, refusing WalkyTalky to `oversee`, or checking why a raw `herdr agent prompt` was denied.
- **Search terms:** agent-ops message, WalkyTalky, oversee, wake, inbox receipt, herdr agent prompt, PreToolUse.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.message-oversee` | Send a structured notice to `oversee` without WalkyTalky or a PTY prompt. | human, llm | cli |
| `feat.message-walky` | Follow up with a live worker or peer through Collie WalkyTalky. | human, llm | cli |
| `feat.message-idle-fallback` | Follow up without Collie only when the pane is idle and interactive-ready. | human, llm | cli |
| `feat.message-wake` | Queue a durable inbox receipt with an immutable wake ID. | human, llm | cli |
| `feat.message-hook-guard` | Deny raw `herdr agent prompt` and WalkyTalky to `oversee` in hooked sessions. | llm | hook |

## How to get to it

From an operator terminal or a hooked agent session, run:

```sh
agent-ops message TARGET --subject "four to six words" --body "message text"
```

The body may also come from remaining words or stdin. Pass `--kind auto|followup|wake` and `--json` when a script needs the structured result.

## Driving it

1. Message a worker or peer with `--kind auto` or `--kind followup`. When `collie` is on `PATH`, the command resolves the live WalkyTalky address from `collie walky who --all --json` by worker name, pane id, tokened address, or tokenless `member/pane` address, then runs `collie walky send ADDRESS --subject SUBJECT` with the body on stdin. Collie holds a mid-turn prompt until the composer is idle.
2. If `collie` is not installed, or Collie refuses a send from outside a pane, the command prompts the pane only when Herdr reports `idle` or `done` and `interactive_ready`. A `working` pane returns a retryable status and does not send Enter. Other Collie send failures stay structured refusals.
3. Message `oversee`, or any oversee alias or pane, with `--kind auto` or `--kind followup`. The command refuses WalkyTalky, files an info brief, and queues an inbox receipt. `--kind wake` queues the inbox receipt only.
4. Pass `--kind wake` for a completion or handoff wake. The command writes a durable inbox receipt with a stable wake ID. Acknowledgment is separate from completion. It never PTY-prompts a working, drafting, focused, blocked, or unknown pane.
5. Read `--json` for `ok`, `target`, `kind`, `route`, `status`, `retryable`, `detail`, `address`, `wake_id`, `brief_id`, and `refused_walkytalky`.

## Gotchas

Hooked Claude, Codex, Grok, and Antigravity sessions deny raw `herdr agent prompt` and redirect to `agent-ops message`. Initial `agent-ops dispatch` runs in Python and is unaffected. Direct `collie walky send` to `oversee`, its pane id, its tokened WalkyTalky address, or its tokenless `member/pane` address is denied; use `agent-ops brief add` or `agent-ops message oversee --kind wake`. A subject must be 4 to 6 words and at most 48 characters. A missing body is a usage error. On a TTY with no body, the command does not wait for stdin. From an operator terminal, Collie's non-pane send refusal falls back to the idle prompt.

## Verification

- Isolated routing, WalkyTalky, idle fallback, wake, and hook replays live in `plugin/tests/test_message.py`.
- ADR 0004 records why division leaders do not send unsolicited WalkyTalky to general `oversee`.
