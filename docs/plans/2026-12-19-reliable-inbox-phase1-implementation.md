---
kind: plan
status: partial
created: 2026-12-19
last_verified: 2026-12-21
---

# Reliable inbox Phase 1 implementation: delivery ledger and Claude Code adapter

Phase 1 adds a delivery ledger beside the existing durable inbox and one host adapter, for Claude Code. It does not build a second inbox. Messages keep their current home in `handoffs/inbox/<queue>.json`. A new module records each delivery attempt, lease, session generation and acknowledgment by message ID. Claude Code hooks offer pending IDs at turn boundaries. No code path types into a pane or reads its composer. Idle wake stays queue-only until a native wake path is proven. This plan implements the [Phase 1 design](2026-12-18-reliable-inbox-phase1.md) for handoff `h-20261218-1125-9935`, following review brief `b-20261219-0332-9534`.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** implementing the reliable inbox delivery ledger or a host inbox adapter, registering their Sprawl modules, or deciding which wake-plan items the inbox resolves.
- **Relates to:** [Phase 1 design](2026-12-18-reliable-inbox-phase1.md) and [interaction-boundary wake gaps](2026-12-15-interaction-boundary-wake-gaps.md).
- **Search terms:** reliable inbox, delivery ledger, inbox_delivery, inbox_hooks, session generation, lease, offered, acknowledged, Claude Code adapter, UserPromptSubmit, Stop, queue-only, wire format, schema_version.

## Start from the inbox that already exists

The durable store the design asks for is already in the repository. Reading master at `a7234ca` shows:

- `wake._queue_message` in `plugin/scripts/agent_ops/wake.py` persists every automated message as an inbox handoff before any notification. It never inspects or submits pane input.
- `handoff_records.Handoff` gives each record an `id`, `created`, `delivered`, `done` and `priority`.
- `wake.receipt_id` dedupes a message by recipient, body and intent key.
- `agent-ops handoff ack` lets only the receiving agent acknowledge a record, through `handoffs_cli._receivable` and `handoff_store.acknowledge`.
- `inbox_cutover` fences the Oversee queue during a migration.

What is missing is the delivery side. The record has no sender provenance, no recipient session generation, no lease, and no `offered`, `unknown` or `failed` state. Delivery still goes through pointer marks in `message_pointer.py`, which reads the composer. Phase 1 adds the missing delivery record and a hook path that replaces the pointer for enrolled sessions.

Building a separate store would create a second message lifecycle for the same notice. That is the dual-lifecycle overlap the [interaction-boundary plan](2026-12-15-interaction-boundary-wake-gaps.md) already counts ten times. So the message stays where it is, and the new module owns only delivery state.

## Phase 1 scope

Progress: item 1, the ledger module `agent_ops.inbox_delivery` with `inbox_delivery_records`, landed in commit `da1ee8c`. Nothing calls it yet; items 2 to 5 remain.


In scope:

1. The delivery ledger module, `agent_ops.inbox_delivery`.
2. The Claude Code hook adapter, `agent_ops.inbox_hooks`, wired to `UserPromptSubmit` and `Stop`.
3. An enrollment flag per session, off by default.
4. Changes to `handoff ack` and `wake._queue_message` so they record into the ledger.
5. Unit tests and an isolated Claude Code harness proof.

Out of scope for Phase 1:

- Codex, Grok and agy adapters. Each follows the same interface once Claude passes, and each gates on its own proof.
- Any native idle-wake call. Claude's SDK session continuation is a candidate, but it is unproven for a running interactive session. Enrolled Claude sessions are queue-only when idle.
- The Collie WalkyTalky bridge. It needs a second adapter to exist first.
- Cross-machine retry and enrolling any live session.
- Removing pointer delivery. Pointers keep serving every session not enrolled.

## Module boundaries

| Module | Files | Owns | Does not own | May import |
| --- | --- | --- | --- | --- |
| `agent_ops.inbox_delivery` (new) | `inbox_delivery.py` | The delivery ledger file per queue, its state transitions, the one active lease per session, attempt counts and retry timing | Message bodies, which stay in `agent_ops.handoffs`; any host I/O | `agent_ops.base`, `agent_ops.tools`, `agent_ops.handoffs` (read only) |
| `agent_ops.inbox_hooks` (new) | `inbox_hooks.py` | Turning a bound session's pending IDs into Claude hook output, and reporting `offered` to the ledger | Deciding state; it reports and the ledger decides | `agent_ops.inbox_delivery`, `agent_ops.base` |
| `agent_ops.wake` (changed) | `wake.py` | Adds one ledger write after a message is persisted | Pointer logic for enrolled sessions | adds `agent_ops.inbox_delivery` |
| `agent_ops.handoffs` (changed) | `handoffs_cli.py` | `handoff ack` also records `acknowledged` in the ledger | Delivery state | adds `agent_ops.inbox_delivery` |
| `agent_ops.hook` (changed) | `plugin/hooks/common/hook.py` dispatch | Calls `inbox_hooks` on `UserPromptSubmit` and `Stop` | Rendering inbox text | adds `agent_ops.inbox_hooks` |

The ledger is the only writer of delivery state. `agent_ops.handoffs` remains the only writer of message records. `inbox_delivery` reads a handoff only to confirm that an ID exists, so the import is one-way and adds no cycle: `handoffs` reaches the ledger only through its CLI file, and `inbox_delivery` never imports `handoffs_cli`.

`hosts.py` stays unchanged. Its module budget is 1,025 lines and nearly full. A separate `inbox_hooks` module keeps inbox rendering out of the gate and event adapters, and gives each later host adapter one place to land.

Before writing code, the implementer reads `agent-practice-sprawl.toml` on the current master, adds the two `[[module]]` entries with the `owns`, `may_import` and `consumers` above, and adds the three new import edges. Under standing ruling `b-20261215-0019-6c56`, the division lead and an independent expert approve the new modules; no owner gate applies.

## Wire format: the delivery ledger

Each queue gets one ledger file beside its inbox: `handoffs/inbox/<queue>.delivery.json`. The ledger writes it atomically with the existing `message_receipts.atomic_write` pattern, under a per-queue lock. Version 1 is a JSON object:

```json
{
  "schema_version": 1,
  "queue": "agent:ovr-sys",
  "messages": {
    "h-20261219-0400-ab12": {
      "sender": "practice:ovr",
      "provenance": "wake_agent:handoff-deliver",
      "receipt": "r-3f9c0a1e",
      "session": {"host": "claude", "session_id": "9b1e...", "generation": 3},
      "queued": 1797660000.0,
      "state": "offered",
      "attempts": 1,
      "lease_until": 1797660300.0,
      "last_event": 1797660001.2,
      "detail": ""
    }
  },
  "sessions": {
    "9b1e...": {"host": "claude", "generation": 3, "enrolled": true, "lease": "h-20261219-0400-ab12"}
  }
}
```

Field rules:

- The message ID is the existing handoff ID. Retries reuse it; nothing mints a new ID for a retry.
- `sender` and `provenance` come from the caller of `wake_agent`, never from message text. The receiver gets the body as untrusted peer data.
- `session.generation` increases each time a new `session_id` binds to the queue, such as a pane recycle or rotation. A message carries the generation that was current when it was queued. A session with a different generation never receives it; the message shows as `failed` with detail `session-generation-mismatch` until someone re-addresses it.
- `state` is one of `queued`, `offered`, `accepted`, `acknowledged`, `failed` and `unknown`.
- `lease_until` is set only while a message holds its session's single lease.

Allowed transitions:

| From | To | Written when |
| --- | --- | --- |
| `queued` | `offered` | A hook emitted the ID to the bound session |
| `offered` | `accepted` | The host reported the hook output was taken, where it reports one |
| `offered` or `accepted` | `unknown` | The lease expired with no acknowledgment |
| `unknown` | `offered` | A later hook retried with the same ID |
| any open state | `acknowledged` | The receiver ran `agent-ops handoff ack <id>` |
| `failed` | `acknowledged` | The currently bound session ran `agent-ops handoff ack <id>` |
| any open state | `failed` | Generation mismatch, missing record, or retry budget spent |

Only `acknowledged` retires a message. `failed` keeps the record and shows it as undelivered with its reason, until the currently bound session acknowledges it. Each bind also closes any handoff still open for a `session-generation-mismatch` record. An unknown `schema_version` makes the ledger refuse to write and report the file, rather than guess.

## Claude Code adapter behavior

On `UserPromptSubmit`, `inbox_hooks` looks up the session's queue and generation, takes the lease for the oldest pending ID, and returns `additionalContext` naming the ID, sender and title. It tells the agent to read the message with `agent-ops handoff list --inbox` and acknowledge it by ID. It reports `offered`.

On `Stop`, when the session holds pending IDs and no lease is live, it returns `decision=block` with the same reason text, so the ending turn continues once. It never blocks twice for the same ID within one lease. This uses the `Stop` reply shape `hosts.py` already emits for Claude.

The adapter never calls Herdr input, pane typing or composer reading. An enrolled session that is idle keeps its messages queued until its next prompt or `Stop`.

Enrollment is a per-session entry in the ledger with `enrolled: true`. Phase 1 sets it only in harness sessions. While a session is enrolled, `wake._queue_message` skips `arm_pointer` for its queue, so one message never travels both paths.

## Scoped proof

Unit tests in `plugin/tests/test_inbox_delivery.py` and `plugin/tests/test_inbox_hooks.py` cover:

- every allowed transition and a refusal for each disallowed one
- one active lease per session under two concurrent writers
- same-ID retry after a lease expires, with no new ID
- generation mismatch leaving the message `failed` and visible
- `handoff ack` by a non-receiver leaving state unchanged
- an unknown `schema_version` refusing the write
- an enrolled queue skipping `arm_pointer`
- a static test that `inbox_delivery` and `inbox_hooks` import nothing from `message_pointer`, `message_composer`, `message_shell` or any Herdr input helper

The isolated harness proof runs Claude Code 2.1.337 with a scratch `HOME` and scratch Agent Ops state, the plugin installed from this checkout, and a disposable Herdr server. It runs the seven design cases from the [Phase 1 design](2026-12-18-reliable-inbox-phase1.md#phase-1-isolated-harness-proof-plan), with idle wake recorded as queue-only. It also records whether `additionalContext` reached the model and whether `Stop` continuation was honored when a second plugin also returns a `Stop` decision. The result goes in a brief, with each case marked passed, failed or unverified. No live session is enrolled from this proof.

`just ci` passes on every implementation commit.

## How this reconciles with the two wake plans

The two earlier draft plans attack wake reliability from the producer side. This plan works on the receiving side. They meet at one rule: one durable record per message and one delivery path per session.

From the [interaction-boundary plan](2026-12-15-interaction-boundary-wake-gaps.md):

- `GAP-07`, unpolled ad-hoc queues: the ledger keys sessions to the canonical queue from `wake.queue_for`. A message to an unpolled queue shows as `queued` with no bound session, instead of vanishing.
- `OVLP-05`, separate `handoff ack` and `handoff done`: Phase 1 records `acknowledged` from `handoff ack` only. The `handoff done` auto-ack fix stays with that plan.
- `OVLP-09`, split `agent:<name>` and division queues: unchanged here. The ledger uses whatever queue `queue_for` returns, so fixing `queue_for` fixes both.
- The pointer flush gaps, `GAP-08` and `GAP-09`, stop mattering for enrolled sessions, because those sessions do not use pointers.

From the wake gatekeeper design:

- Its single outbox per destination is this inbox plus its ledger. The gatekeeper decides whether a producer may queue a message. The ledger decides how a queued message is offered and retired. The gatekeeper should write into `wake._queue_message`, not into a second outbox.
- Its stable intent key maps to the existing `receipt` field. Phase 1 stores it unchanged and does not redefine it.
- Its rule to keep an ambiguous send pending until a receipt resolves it matches the `unknown` state with same-ID retry.
- Its cooldowns, circuit breaker and Garden recurrence detectors are not part of this plan.

Unmerged branches checked on 2026-12-19: `dispatch/d-20261219-0301-3074` changes only one plan, and `dispatch/d-20261219-0302-2fea` changes only `garden_comms.py` and two tests. Neither touches `message_pointer.py`, `wake.py` or `hosts.py`. Unmerged `dispatch/d-20261218-0846-02ec` at `b907dcc` is an older copy of the placeholder fix already on master in `5c6bf14`; drop it rather than merge it.

## Sprawl scope

Two new modules, `agent_ops.inbox_delivery` and `agent_ops.inbox_hooks`, and three new import edges: `wake → inbox_delivery`, `handoffs → inbox_delivery` and `hook → inbox_hooks`. The import from `inbox_delivery` to `handoffs` is a fourth. Each goes into `agent-practice-sprawl.toml` before code lands, with the lead and expert approval briefs cited in comments, as the existing entries do. No third-party dependency. No line is removed from `message_pointer.py` in Phase 1; the shrink comes when the last session is enrolled.

## Complexity budget

Measured on master `a7234ca`: `message_pointer.py` is 220 lines, `wake.py` 245, `wake_inbox.py` 158 and `hosts.py` 719. The `agent_ops.wake` module budget is 909 lines and `agent_ops.hosts` is 1,025.

Phase 1 is smaller than the design's 1,200-line estimate because it reuses the existing message store and defers three adapters and the Collie bridge.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 6 | 2 | 0 | Delivery ledger and Claude hook adapter. The message store already exists. |
| New external services or daemons | 0 | 0 | 0 | Hooks and the existing CLI carry delivery. |
| New protocols or wire formats | 0 | 0 | 0 | The delivery ledger file is internal to agent-ops, so it is not a wire format; it keeps `schema_version`. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | `inbox_hooks` is the adapter interface later hosts reuse; it wraps no framework. |
| Dependencies | 0 | 0 | 0 | Standard library and existing state helpers. |
| New lines, estimated | 650 | 650 | 0 | 240 ledger, 130 Claude adapter, 30 across `wake.py`, `handoffs_cli.py` and the hook dispatch, 250 tests. |

No row is over budget, so the plan needs no approval line. The two new modules are 2 of the 6 that Sprawl's `[plans]` limit allows. Expert brief `b-20261219-0435-cbdb` justifies both. The ledger cannot go into `agent_ops.wake`: that module is 751 lines against a 909-line budget, so about 240 more lines would overflow it, and it has 15 consumers. `agent_ops.handoffs` is already 1,150 lines against a 950-line budget, and it must stay the only writer of message records. `inbox_hooks` stays outside `agent_ops.hosts` because that module spans six files, including `gates.py` and `notify.py`, and the later Codex, Grok and agy adapters need one home.

The delivery ledger is not a wire format under the agent-practice-sprawl rules in `docs/checks.md`, per expert brief `b-20261219-0435-cbdb` and lead ruling `b-20261219-0435-ad6c`. Its only writer is `agent_ops.inbox_delivery`, and its readers are `inbox_hooks`, `wake` and `handoffs_cli`, all inside agent-ops. The same tool owns the format and all its consumers. This holds only while the Collie bridge reads delivery state through agent-ops and never reads the file. The file keeps `schema_version` so a later reader can detect a format change.

The `agent_ops.wake` and `agent_ops.handoffs` budgets each need about 15 more lines; the implementer measures the real change and asks the lead for those raises with the module grants.

## Library search

Not needed: the plan adds no third-party dependency. The ledger is one JSON file per queue with a lock and an atomic write, which `message_receipts.atomic_write` and the existing state helpers already do. No library would replace a meaningful part of that.

## After Phase 1

Once the Claude proof passes, add the Codex, Grok and agy adapters to `inbox_hooks`, each with its own proof. Then build the Collie bridge, enroll one live session at a time behind the cutover fence, and remove pointer delivery for a queue when its last session is enrolled.
