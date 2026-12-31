---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-30
actors: [human, llm]
surfaces: [cli, hook]
---

# Send follow-ups and wakes with agent-ops message

Use `agent-ops message` to reach a worker, a peer, or `oversee` without typing into a live pane. The command picks WalkyTalky, an idle prompt, a brief, or a durable inbox receipt from the target and `--kind`.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-30
- **Read when:** sending a follow-up or wake, refusing WalkyTalky to `oversee`, or checking why a raw `herdr agent prompt` was denied.
- **Search terms:** agent-ops message, WalkyTalky, oversee, wake, inbox receipt, inbox pointer, herdr agent prompt, PreToolUse, idle-only, force, check-stale, delivery receipt.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.message-oversee` | Send a structured notice to `oversee` without WalkyTalky or a PTY prompt. | human, llm | cli |
| `feat.message-walky` | Follow up with a live worker or peer through Collie WalkyTalky. | human, llm | cli |
| `feat.message-idle-fallback` | Follow up without Collie only when the pane is idle and interactive-ready. | human, llm | cli |
| `feat.message-wake` | Queue a durable inbox receipt with an immutable wake ID, and point an idle desk at it. | human, llm | cli |
| `feat.message-hook-guard` | Deny raw `herdr agent prompt` and WalkyTalky to `oversee` in hooked sessions. | llm | hook |
| `feat.message-delivery-mode` | Hold a follow-up until the pane is idle with an empty composer, or force an urgent interrupt. | human, llm | cli |
| `feat.message-read` | Tell a busy local Claude worker that a message is waiting, and let it read the message mid-turn. | llm | cli, hook |
| `feat.message-stale-check` | Detect undelivered messages past the timeout and escalate once per threshold. | human, llm | cli |

## How to get to it

From an operator terminal or a hooked agent session, run:

```sh
agent-ops message TARGET --subject "four to six words" --body "message text"
```

The body may also come from remaining words or stdin. Pass `--kind auto|followup|wake`, `--priority urgent|high|normal|low` (or `--urgent`), `--delivery idle-only|force`, `--timeout-minutes N`, and `--json` when a script needs the structured result. Run `agent-ops message check-stale` to retry held receipts and escalate any message still undelivered past its timeout.

## Driving it

1. Message a worker or peer with `--kind auto` or `--kind followup`. When `collie` is on `PATH`, the command resolves the live WalkyTalky address from `collie walky who --all --json` by worker name, pane id, tokened address, or tokenless `member/pane` address, then runs `collie walky send ADDRESS --subject SUBJECT` with the body on stdin. Collie holds a mid-turn prompt until the composer is idle.
2. If Collie refuses a send across spaces, a registered division lead can reach a local worker in its division's worker workspace or a live pane recorded as its own dispatch. Agent Ops checks that relationship before retrying. If `collie` is unavailable or the caller is outside a pane, the command prompts the pane only when Herdr reports `idle` or `done` and `interactive_ready`. A `working` pane returns a retryable status. Other Collie send failures stay structured refusals.
3. Message `oversee`, or any oversee alias or pane, with `--kind auto`, `--kind followup`, or `--kind wake`. The command refuses WalkyTalky and queues one single-writer inbox receipt in `handoffs/inbox/oversee.json` without filing a duplicate brief. `--priority urgent|high` (or `--urgent`) preserves priority on the inbox receipt and wake pointer.
4. Pass `--kind info` to report a completion that requires no Oversee action.
   The command records an info brief, returns its ID, and leaves the inbox and
   wake state alone. Read it with `agent-ops brief list --division oversee`.
   Use an Oversee name and leave priority and delivery settings at their defaults.
   Pass `--kind wake` for work that needs the receiving desk's attention. The command writes a durable inbox receipt with a stable wake ID. Acknowledgment is separate from completion. A configured desk is found by any of its names, such as `<short>:ovr`, even while it is stopped. A target that matches no desk or pane is refused and not retried, unless Herdr did not answer. It then types one short inbox pointer into the desk when Herdr reports it `idle` or `done`, `interactive_ready`, and not focused, and its visible composer is empty. The pointer names `agent-ops handoff list --division agent:NAME --inbox`. It never types into a working, drafting, focused, blocked, or unknown pane, or into a composer that holds text or cannot be read. A held pointer stays owed, and the next `agent-ops handoff deliver` retries it. A pointer that starts no turn is typed at most three times to one session. New mail or a new session starts that count again. Each notice is also counted on its own: after 10 sends it triggers no more pointers and shows only as `+N older unread`, while newer mail still gets its own 10. A prompt that times out or fails after Herdr ran counts as a send. When a notice reaches 10 without a confirmed pointer, General Staff gets one inbox alert per desk and pass that lists those notices; if the muted desk is General Staff, the alert is a blocker brief instead. A send count that cannot be read is treated as 10. Resending such a message says the desk has reached its send limit. Desks with urgent unread notices go first in each pass. The JSON `detail` says whether the pointer was typed or held. General Staff can receive a pointer on a later handoff delivery pass when the [Oversee opt-in](standing-handoffs.md#oversee-inbox-pilot) is enabled.
5. The default `--delivery idle-only` holds a worker or peer follow-up while the pane is not idle, is focused, has a nonempty composer, cannot be read, shows no composer, or cannot be resolved. It resolves pane ids from WalkyTalky addresses such as `herdr:w1:p2` and `member/w1:p2`. It never interrupts a running turn or draft. When `--delivery idle-only` cleanly holds a send for a resolved busy, focused, not-interactive-ready, or nonempty-composer pane, the command prints the hold detail to stdout and exits `0` (keeping `receipt_state: "held"` and `retryable: true` in `--json`); an unresolved target or error still prints to stderr and exits `1`. `--delivery force` is the explicit interrupt path. It Herdr-prompts the worker pane even when Collie is on `PATH`. It still refuses WalkyTalky and PTY prompts to `oversee` and its pane. It records a durable receipt. It keeps the receipt held when the composer stays nonempty, cannot be read, or cannot be identified. A held force retry waits until it can identify the composer. A Claude queue footer counts as delivery when the queued text matches the receipt. A held retry leaves an unrelated queued entry in place.

   When Herdr confirms that a recorded dispatch pane is gone, the follow-up fails with `target-gone`. The result names the dispatch to continue. Agent Ops keeps the messages together in one open info brief (or blocker brief for `--urgent`) for that dispatch. Stale checks skip terminal `target-gone` receipts.
6. Every send writes `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/messages/<id>.json` with `created_at`, `delivery_mode`, `state` (`pending`, `held`, `delivered`, `failed`, or `expired`), `timeout_minutes`, and `escalation_state`. The timeout defaults to 10 minutes, or to `[message] timeout_minutes` in the local host file. A missing or unreadable host file keeps 10. A retry that reloads a delivered receipt does not send the message again, a later failure cannot overwrite `delivered`, and a later write keeps the later `escalation_state`.
7. Run `agent-ops handoff deliver` to process held idle-only messages on demand. It retries held messages even after their timeout. Delivery still requires an idle, interactive-ready pane with an empty composer and follows the normal focus checks. The command reports deliveries and failures by receipt ID. Use `--division NAME` to limit processing to receipts assigned to that division.
8. `agent-ops message check-stale` retries pending, held, or failed receipts, then escalates a still-undelivered message once per threshold: retry, then a division-leader blocker brief, then an `oversee` inbox receipt. The command exits 0 when a retry delivers every stale receipt and the scan records no errors. `--json` keeps leftover stale receipts in `findings` and scan failures, including unreadable receipt files, in `errors`. `agent-ops clean`, `agent-ops garden`, and `agent-ops tick` run the same check. Garden, clean, and tick dry-run report stale receipts and scan errors, and they do not retry or escalate. An all-runs `agent-ops tick` or `tick-schedule` pass escalates once. The timer runs `handoff deliver --skip-messages` so its handoff step leaves receipt processing to the stale check. A targeted `agent-ops tick RUN` reports stale receipts and does not escalate. A tick with no running runs still reports those stale receipts and scan errors. Escalation reloads the receipt under the send lock and skips a receipt that is already `delivered` or `expired` before it files a leader brief or an `oversee` wake.
9. Read `--json` for `ok`, `target`, `kind`, `route`, `status`, `retryable`, `detail`, `address`, `wake_id`, `brief_id`, `refused_walkytalky`, `receipt_id`, `delivery_mode`, `receipt_state`, `timeout_minutes`, `escalation_state`, and `priority`.
10. Run `agent-ops message read` inside a dispatched worker to print its waiting messages, labelled as untrusted peer text. Each printed message becomes `delivered`, so the idle retry does not type it again. Long output is split: the command says how many messages are left, and they stay held until the next read. A message longer than 20,000 characters is not printed. The command prints the path of its stored file instead, marks it `delivered`, and the worker reads the `body` field there. `--json` prints one object per message.

    To have the hook announce waiting messages, set `mid_task_notice = true` under `[message]` in the local host file. It is off by default. After a tool call, a local Claude worker then sees one line with the count and the read command. The line appears once for each new message and never for a subagent's calls. The list of waiting messages for each worker is `messages/waiting/<dispatch-id>.json`. Launch instructions, offloaded workers and other agent kinds are not listed. Receipts store `delivered_at` from this version on. In older receipts it is missing and reads as 0.

## Gotchas

Hooked Claude, Codex, Grok, and Antigravity sessions deny raw `herdr agent prompt` and redirect to `agent-ops message`. Initial `agent-ops dispatch` runs in Python and is unaffected. Direct `collie walky send` to `oversee`, its pane id, its tokened WalkyTalky address, or its tokenless `member/pane` address is denied; use `agent-ops brief add` or `agent-ops message oversee --kind wake`. A subject must be 4 to 6 words and at most 48 characters. A missing body is a usage error. On a TTY with no body, the command does not wait for stdin. From an operator terminal, Collie's non-pane send refusal falls back to the idle prompt.

## Verification

- Isolated routing, WalkyTalky, idle fallback, wake, manual delivery, and hook replays live in `plugin/tests/test_message.py`. Delivery modes, receipts, and stale escalation live in `plugin/tests/test_message_receipts.py`.
- ADR 0004 records why division leaders do not send unsolicited WalkyTalky to general `oversee`.
