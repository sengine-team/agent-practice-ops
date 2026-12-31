---
kind: plan
status: partial
created: 2026-12-18
last_verified: 2026-12-21
---

# Reliable agent inbox, Phase 1: durable protocol and isolated host proofs

Agent messages will move to a durable Agent Ops inbox that never types into or reads a pane's composer. Session hooks offer pending message IDs at turn boundaries, and a proven native session API starts a turn when the agent is idle. Phase 1 builds the protocol and one local adapter, then proves each host in isolated harness sessions. No live session is enrolled until its host passes. This plan covers handoff `h-20261218-1125-9935`. The [implementation plan](2026-12-19-reliable-inbox-phase1-implementation.md) sets modules, wire format, proof and budget.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** designing or implementing agent-to-agent message delivery, changing `message_pointer.py` or `wake_inbox.py`, adding a host inbox adapter, or bridging Collie WalkyTalky.
- **Relates to:** [implementation plan](2026-12-19-reliable-inbox-phase1-implementation.md) and [interaction-boundary wake gaps](2026-12-15-interaction-boundary-wake-gaps.md).
- **Search terms:** reliable inbox, no pane typing, composer draft, message pointer, wake inbox, hook delivery, acknowledgment, Collie bridge, host matrix.

## Why composer reading fails

Pointer delivery today decides whether a pane is safe by reading its screen. At checkout `02c9ae3`, before the placeholder fix, `plugin/scripts/agent_ops/message_pointer.py` parses visible prompt glyphs and placeholder strings. It treats any screen it does not recognize as a draft and holds delivery. It then deletes and re-arms pointer marks around typed prompt delivery. `plugin/scripts/agent_ops/wake_inbox.py` tracks unread IDs and watermarks.

On 2026-12-18 this held five owner handoffs to `ovr-sys`, an agy session running Gemini 4 Neon. Its composer showed only the placeholder `Auto mode: edits & safe commands auto-approved`, yet `agent-ops handoff deliver` kept reporting a draft, even after Ctrl+U. The owner had to approve a manual clear (briefs `b-20261218-1125-a4ba` and `b-20261218-1125-32e6`). Collie WalkyTalky has the same weakness. The owner asked for a real inbox channel that depends on neither screen scraping nor typing.

The placeholder fix for `ovr-sys` landed separately in commit `5c6bf14` on 2026-12-18 at 09:16 EST. `message_pointer.py` now treats `Auto mode: edits & safe commands auto-approved` alone, with `(shift+tab to cycle)`, and the status footer as an empty composer, with tests in `test_message_pointer.py`. That fix keeps screen reading; this plan removes the need for it.

## Chosen design: durable inbox plus hooks plus native wake

Use a hybrid, as architecture brief `b-20261218-1126-d455` recommends. Each part covers a gap the others leave.

- **The durable Agent Ops inbox is the authority.** A message exists once it is persisted, whatever happens to any pane.
- **Session-bound hooks offer pending IDs at turn boundaries.** `UserPromptSubmit` (or agy `PreInvocation`) adds pending IDs as context. `Stop` can continue a turn that is ending. Hooks run only when the harness calls them, so they cannot wake an idle agent.
- **A proven native session API starts a turn when the agent is idle.** A native API alone needs durable retry and acknowledgment, which the inbox supplies.
- **Nothing types into or reads a composer.** Where a host has no proven wake path, the message waits for the next natural turn or for explicit operator action. There is no hidden terminal fallback.

Herdr lists a prompt command, but nothing inspected proves it is a native API that preserves drafts. Treat it as unverified and do not use it as the wake path.

## Responsibilities by module

| Part | Owns | Does not own |
| --- | --- | --- |
| Inbox store | Message records, state transitions, leases, retry timers, dedupe keys | Delivery to any host |
| Host adapter, one per host | Rendering hook output, calling a proven native wake API, reporting the result | Message state; it reports, the store decides |
| Hook entry points | Reading pending IDs for the bound session and emitting them | Retiring messages |
| Receiver acknowledgment command | Marking a message acknowledged by ID | Deciding what the message means |
| Collie bridge | Mapping Collie IDs and acknowledgments into the inbox | A second, independent delivery attempt |

The store is the only writer of message state. Adapters and hooks report what they did; the store records it.

## Durable protocol contract

Persist these fields before any notification is attempted:

- message ID
- recipient session generation, so a recycled pane or rotated session cannot receive another session's mail
- authenticated sender and provenance
- payload
- queued timestamp

Each recipient session holds at most one active delivery lease. Delivery states are reported separately: `offered`, `accepted`, `acknowledged`, and `failed` or `unknown`. An offer is not a read. Only the receiver's acknowledgment retires a message.

After a timeout or crash, retry with the same message ID. The receiver dedupes by ID, and message effects must be idempotent. The protocol promises at-least-once delivery, not exactly-once.

These failures must keep the record and show an actionable undelivered state:

- a recycled pane
- a session rotation
- an offline machine
- a failed hook
- a race at `Stop`
- a lost response
- a manual draft in the composer
- a duplicate message

The receiver gets peer text as untrusted data, never as owner authority.

## Host matrix

Host probe `b-20261218-1128-d16d` inspected installed clients without sending turns or changing live APIs. Every entry below comes from documentation or existing adapter code, not from an end-to-end test. Resuming a session does not prove safe delivery to a running process.

| Host | Version | Turn-boundary hooks | Idle wake candidate | Unverified |
| --- | --- | --- | --- | --- |
| Claude Code | 2.1.337 | `UserPromptSubmit`, `Stop`; Agent Ops adapter uses `Stop` with `decision=block` and a reason | SDK session continuation; resume | Delivery to an already running interactive session |
| Codex | 0.178.0 | `UserPromptSubmit`, `Stop` | Resume with prompt; app-server thread and turn control | Whether hook `additionalContext` is accepted; whether app-server can address the existing interactive session |
| Grok | 2.0.21 | `UserPromptSubmit`, `Stop` | Agent stdio, WebSocket serve, and leader | Injection into an existing TUI; prompt-context output from hooks |
| agy (Antigravity) | 1.6.0 | `PreInvocation` with `injectSteps` on every model call; `Stop` with `decision=continue` and a reason | `agentapi send-message --as-user`, named in automation docs | `agentapi` is not on PATH; existing-session HTTP method and live delivery not seen |

`plugin/scripts/agent_ops/hosts.py` already renders `Stop` continuation differently for agy. A `Stop` continuation applies only while a turn is ending. It does nothing for a fully idle agent. Until a host's wake path is proven, its messages queue until a hook fires or the next turn starts.

## Phase 1 isolated harness proof plan

Phase 1 builds the durable store and one local adapter, then proves each host in isolated harness sessions with a scratch home. It touches no live session.

For each host, prove these cases end to end:

1. **Idle wake.** A message to an idle session starts a turn through the native API, or the host is marked queue-only.
2. **Busy boundary.** A message sent mid-turn is offered at the next `UserPromptSubmit`, `PreInvocation`, or `Stop`, exactly once per offer.
3. **Draft preservation.** Text typed in the composer survives delivery unchanged.
4. **Restart.** A message queued before the session restarts is offered after it.
5. **Session identity.** A message addressed to an old session generation is not delivered to its replacement.
6. **Acknowledgment.** Only the receiver's acknowledgment retires the message; an offer alone leaves it pending.
7. **Ambiguous response.** A lost or garbled reply leaves the message in `unknown` and retries with the same ID.

Also prove, per host, that hook context actually reaches the model and that `Stop` continuation is honored. Check what happens when the Agent Ops `Stop` decision conflicts with another plugin's `Stop` decision.

The proofs answer these specific questions:

- Claude: `UserPromptSubmit` and `Stop` behavior, and SDK session continuation.
- Codex: hook output acceptance, app-server thread and turn control, and whether app-server can reach the existing interactive session.
- Grok: hook output and `Stop`, and any supported session API.
- agy: `PreInvocation` and `Stop`, and a supported chat API.

Do not claim a host API exists until its proof passes. A host gates on its own proof; one host's failure does not hold the others.

After Phase 1, enable cross-machine retry, then roll out one session at a time.

## Proposed: show an unread count between tool calls

Status on 2026-12-30: built with the switch off by default. The live install still needs the owner's approval. This work is separate from Phase 1. A busy worker should learn that a message is waiting without having to finish its turn first. The turn-boundary offers above cannot do that, because a dispatched worker often runs as one long turn.

The records show the cost. Between 12 and 30 December, 293 of 891 follow-ups to workers and peers (33%) were never marked delivered, against 4% for desks. A notice could not have fixed all of them: 121 were sent after the worker had filed its first report. Some of the 293 did arrive, so 33% is an upper estimate.

The idea comes from the s³ paper ([arXiv 2611.08615](https://arxiv.org/abs/2611.08615)). Its agents get an unread count while they work and choose when to read. The paper does not test the notice by itself. The Agent Practice Research evaluation `docs/research/2026-12-30-s3-learned-swarm-coordination.md` holds the counts and their limits.

### Use the held messages that already exist

`agent-ops message` already stores every follow-up under `messages/` and marks it `held` while the worker is busy. Of the 293 undelivered follow-ups, 254 name a dispatched worker by agent name or pane ID, and 133 of those were sent before the worker's first report. The notice can therefore start from these records.

This needs no inbox enrollment. Moving workers to the durable inbox first would be a larger change with two open problems. No session was enrolled on 2026-12-30, and only the receiving Claude session can bind itself. An enrolled session that is idle also has nothing to start its next turn. Under this proposal, an idle worker still gets its message typed in, as it does today.

### What the worker sees

After a tool call, the hook adds one line with the count and the read command. It includes no subject or body, because those are untrusted peer text. It names no sender, because the stored messages do not record one.

```text
2 Agent Ops messages are waiting. Read them with: agent-ops message read
```

- Show the line once for each new message ID. A bare count is not enough: if one message is read and another arrives, the count stays the same.
- Show nothing for a subagent's tool calls, since the message is for its parent.
- Show nothing when the hook already has another reply for that call. Try again after the next one.
- Never block the tool call. If the record cannot be read, log the error and show nothing.

### What to build

Start with Claude workers on the local machine. Offloaded workers keep their state on another host, so they are out of scope.

1. **Record what is waiting.** When a follow-up is held for a recorded local dispatch, add its ID to one small file for that dispatch, `messages/waiting/<dispatch-id>.json`. The hook then checks one path and never scans the message folder. Several modules can close a message, so the list may hold closed ones. The hook and the read command load each listed message by ID and drop any that is no longer `pending` or `held`.
2. **Add `agent-ops message read`.** It finds the worker by `AGENT_OPS_DISPATCH_ID`, prints its waiting messages in full and labels them as peer text. It marks each one `delivered` under the existing send lock, so the idle retry cannot type the same message again.
3. **Record when a message was delivered.** Stored messages have a creation time but no delivery time. Add one, and let the parser accept older messages without it. The success measure below needs it.
4. **Answer `PostToolUse`.** `hook.py` returns the line as `additionalContext` and marks those IDs as announced in the waiting file. The plugin already registers this event, so no new hook entry is needed.
5. **Add a switch.** `mid_task_notice` in the `[message]` table of `host.toml` is off by default. The hook reads it only when a waiting file exists, so turning it off also reaches running workers.

Change the waiting file only under its own lock, with an atomic write. The hook tries that lock once without waiting. If the lock is busy, the hook shows nothing and tries again after the next call. The hook never takes the send lock. No code may take the send lock while holding the waiting-file lock, or the two could deadlock. The read command copies the IDs, releases the file lock, handles each message under its send lock, then locks the file again to drop the closed ones.

Keep the waiting file and its rules in one new module, `agent_ops.message_waiting`. Its importers are the message delivery and command modules and `agent_ops.hook`. Register the module and those edges in `agent-practice-sprawl.toml` before writing code. Expect about 150 lines of code and 200 of tests.

### How to prove it

Run these cases in an isolated Claude harness, with a scratch home and scratch state:

1. A message sent during a long tool call is announced after that call, in the same turn, and the worker reads it before it stops.
2. Three more tool calls with no new message add no more lines.
3. One message is read and another arrives before the next tool call. The new one is announced.
4. The idle retry and `message read` run at the same moment. The message reaches the worker once.
5. The worker goes idle without reading. The message is typed in, as today.
6. The worker has gone. The send still fails as `target-gone`.
7. The message expires before the next tool call, through the stale check and through pointer retirement. Nothing is announced either way, and the existing escalation still runs.
8. A damaged waiting file leaves the tool result unchanged.
9. A subagent's tool calls show nothing.
10. A sender adds a message while two parallel tool calls announce earlier ones. No message is lost and none is announced twice.
11. With the switch off, a running worker sees nothing and held messages behave as they do today.

Case 1 also proves that Claude passes `additionalContext` from `PostToolUse` to the model. Stop if it does not. Measure the time added to a tool call with and without a waiting file, because the hook runs after every call and has a five-second limit.

### Approval, success and rollback

Ask the owner before the live install. The hook file does not change, but the code it runs does, in every session that loads the plugin. When asking, say that only local Claude workers with a waiting message are affected.

Judge the notice after two weeks, using follow-ups sent to local Claude workers before the worker's first report. The baseline for 12 to 30 December is 50 of 87 delivered (57%). The evaluation gives the matching rules.

Old records cannot show whether a message arrived before that report, so compare the same simple share: sent before the report and ever delivered or read. Report the stricter share, delivered or read before the report, beside it for the new period only.

- **Keep it** if the simple share reaches 90% and missing reports stay under 2%. Both limits are our choice. The missing-report baseline for Claude is 14 of 1,823 builds and investigations (0.8%).
- **Otherwise turn it off.** Set the switch to off. Held messages then follow today's path, so none need to be moved.

Codex, Grok and agy follow only after their own proofs. When workers later move to the durable inbox, that delivery replaces this notice.

## Collie WalkyTalky bridge and migration

Collie 1.32.4 keeps its own inbox and pins pane identity with a token. It holds sends to busy panes or panes with drafts. It reports typed and uncertain sends separately. Its documented wake can type into the pane, and its send status explicitly does not prove the message was read.

The bridge must preserve Collie's semantics:

- the authenticated sender
- the `wt_` ID
- reply, off, and space behavior
- cancellation

The bridge maps Collie IDs and acknowledgments into the Agent Ops inbox. It does not mark a message read when it is only offered. It never lets Collie and Agent Ops make two independent delivery attempts for one message.

Migrate per session behind a cutover fence, with a rollback path, while both inboxes stay readable. Once a session is enrolled, its legacy typed transport is disabled. No message is sent twice during migration.

## Verification

- `just ci` passes on every implementation commit.
- Each host's Phase 1 proof runs in an isolated harness and records its result as a brief, including any case marked unverified or queue-only.
- Regression tests cover the store's state transitions, lease exclusivity, same-ID retry, receiver dedupe, and session-generation mismatch.
- A test asserts that no inbox delivery path calls pane typing or composer reading.

## Sprawl scope

This plan is docs only. The implementation will likely add new modules: the inbox store, a host adapter layer, and the Collie bridge. Before writing code, the implementer registers each new module and its import edges under the repository's Sprawl rules. Expert-recommended new modules and splits proceed under the standing new-module ruling, so they need no owner approval. If the implementation needs a third-party dependency, it follows the dependency review rule. Retiring the typed pointer path in `message_pointer.py` should shrink code. Measure it so the removal is counted.

## Complexity budget

This plan commits no code, so its own budget rows stay at zero. The implementation plan carries the real budget. Expect three new modules (inbox store, host adapter layer, Collie bridge), one new wire format (the durable message record), one adapter interface per host, no new daemon, and about 1,200 lines: 400 store, 400 adapters and hooks, 150 bridge, and 250 tests. Removing typed pointer delivery from `message_pointer.py` offsets part of that growth.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Design only; modules are budgeted in the implementation plan. |
| New external services or daemons | 0 | 0 | 0 | Hooks and the existing Agent Ops CLI carry delivery. |
| New protocols or wire formats | 0 | 0 | 0 | The message record is budgeted in the implementation plan. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Adapters are budgeted in the implementation plan. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

Not needed: Python's standard library and the existing Agent Ops state helpers supply storage, leases, and retry. Each host's native API is reached through that host's own CLI or documented endpoint. The work adds no dependency.
