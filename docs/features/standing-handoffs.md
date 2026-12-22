---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-13
---

# Standing handoffs

A live division leader picks up open handoffs, ready plans and authorized garden
fixes until the division pauses, stops or runs out of ready work. Add
`--run LENGTH` only when the owner requests time-boxed batches.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-13
- **Read when:** delivering a standing order or checking its linked runs.
- **Search terms:** handoff list, inbox receipt, standing order, run link, completion.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.deliver-standing-order` | Queue, deliver, and inspect a standing handoff. | human, llm | cli, tui |
| `feat.link-handoff-run` | Link a requested batch and mark the order complete. | llm | cli |
| `feat.follow-up-on-handoff` | Queue a follow-up when a dependency brief arrives, the investigation closes, or review is overdue. | human, llm | cli, tui |

## How to get to it

Run `agent-ops handoff list --division DIVISION --json` to inspect an order, its
delivery and completion times, and its linked run IDs. Add `--all` for completed
orders.

Record a completion that requires no follow-up with
`agent-ops brief add --division DIVISION --severity info --title TITLE --summary SUMMARY`.
Oversee completion reports can also use `agent-ops message oversee --kind info`.
The brief appears in the division ledger and garden without an inbox wake or
an acknowledgment.

## Driving it

1. From an orchestrator session queue work with
   `agent-ops handoff add DIVISION TITLE MESSAGE`. Save the printed handoff ID.
   Add `--run 8h` if the owner requests eight-hour batches.
2. The receiving lead opens `agent-ops handoff list --division DIVISION` and
   reads the queued order. Use `--inbox` when adding an order that needs an
   out-of-band receipt. The receiving lead records that receipt with
   `agent-ops handoff ack ID`.
3. Dispatch ready work from the receiving division. For a timed order, use the handoff ID with the
   `agent-ops start 8h --title TITLE GOAL --plan PLAN --tick --handoff ID` command
   with the approved plan. Confirm that the order lists the new run's ID.
4. When the order's work is done, run `agent-ops handoff done ID`. Confirm its
   completion through `handoff list --all`.

## Gotchas

Inbox acknowledgment records receipt and leaves completion to `handoff done`.
An interactive session that the owner told to close another desk's handoff adds
[`--owner-said`](merge-holds.md#acting-on-the-owners-direction).
Use plan frontmatter `readiness: waiting-on-decision` or `readiness: parked` to
omit a waiting plan from ready-work checks. Remove the field when work can resume.
If an open division decision brief or hold covers everything in a check, copy
the check's `ready-work:<division>:<fingerprint>` key onto its own line in the
brief summary or use it as the hold key. The delivery pass skips that fingerprint
until the brief is resolved or the hold is released.

`handoff ack` refuses a ready-work check until every listed item is covered.
Cite `--dispatched ID` for an active dispatch of the division whose prompt
names the item, or `--hold ID` for an open hold whose detail has a `files:` line
and an `items:` line naming the item, keyed to an active dispatch that changes
every listed file. Both flags repeat. The `ready-work:` key above still covers
the whole check. `--new` and `--all` acknowledge the other notices, leave
uncovered checks in the inbox and exit 1. See
[determinism guards](determinism-guards.md).

A linked run needs an open handoff ID. Herdr must show an active linked worker
for the run to suppress reminders. The first delivery covers an order with no
linked runs. The tick sends one notice when it finds no active worker for a
linked run. If the order stays unattended, the tick files one blocker brief.
The grace period is 90 minutes from first delivery for an order with no runs
and one hour from the notice for a linked run. Linking a new run resets the cycle.
`agent-ops dispatch` links its dispatch ID to every handoff ID its task text
names, so an order worked by a dispatched worker counts as acted on. Tests:
`plugin/tests/test_dispatch_handoff_link.py`.
The delivery tick records when it queues a notice. The receiver
uses `agent-ops handoff list --division DIVISION --inbox` to read the notice
and `agent-ops handoff ack ID` to record its first receipt. Automatic messages
reach the same inbox while a desk is working, blocked, drafting, or between sessions.
After each delivery, `agent-ops handoff deliver` types one short pointer to the
inbox into the division leader's desk. It types only when Herdr reports the desk
`idle` or `done`, `interactive_ready`, and not focused, and the visible composer is
empty. A busy or drafting desk keeps the pointer owed. A later `handoff deliver`,
from the tick timer or by hand, types it once the desk is idle, or drops it once
every notice is acknowledged. The command reports newly queued notices, eligible
unread notices and how many panes received a pointer. It also names each pane
that received a pointer or is still holding one.

During delivery, Agent Ops can return open inbox notices for a retired
`agent:ovr-*` name to Oversee. It checks that Herdr lists agents, and that
neither a live agent nor a configured desk matches the old name. With the
Oversee inbox in `legacy` or `inbox` mode and no migration pending, it copies
the notice with its original ID in the message, marks the original done,
and queues an Oversee pointer.

Use `agent-ops divisions pause DIVISION` to hold automatic pickup and
`agent-ops divisions resume DIVISION` to allow it again. The same open work
can wake an idle desk again after a 30-minute cooldown.

## Follow up after a blocker

Queue the next check before ending the turn. Use the investigation handoff ID
as the dependency, and name the existing blocker or decision in the action.

```sh
agent-ops handoff add DIVISION "Review the runner receipt" "Check the receipt and update the existing blocker." --after INVESTIGATION_ID
```

The next delivery tick wakes the follow-up when the dependency is marked done,
its division files a closure brief after the follow-up was queued, or 30 minutes
have passed since queuing. To file a closure brief, use `Closed handoff ID` or
`Resolved handoff ID` as the title or as the first sentence of the summary.
Replace `ID` with the exact dependency handoff ID.

Use `agent-ops divisions --report --refresh` to see the queued action and
dependency. Use `agent-ops handoff list --division DIVISION` to read the action.
Closing the follow-up cancels its wake.

## Oversee inbox pilot

The Oversee inbox pilot holds automated wakes and pane replacement for the singleton Oversee desk.
Other divisions keep their current delivery routes. Use this selector during an authorized cutover.

```toml
[inbox_cutover]
division = "oversee"
mode = "hold"
```

1. Enter hold. Let old delivery processes finish. Reconcile pending legacy IDs with
   the receiving lead. Leave prior receipts, completed work, obsolete work, and
   ambiguous rows in the legacy ledger.
2. Move only confirmed IDs with `agent-ops handoff migrate-oversee ID [ID ...]`.
   A retry keeps the same ID. After interruption, stay in hold and run
   `agent-ops handoff migrate-oversee --resume`. Verify the IDs with
   `agent-ops handoff list --division oversee --all --json`.
3. After verification, set `mode = "inbox"`. New Oversee handoffs go to the inbox.
   Retrying a producer with the same `--receipt ID` keeps its first row. The
   receiving lead can read the inbox in Herdr or use
   `agent-ops handoff list --division oversee --inbox --json`.
   Acknowledgment saves the first receipt time. Completion takes a separate command.
4. To roll back, return to hold. Let writers finish and resume any unfinished
   migration. Keep the committed inbox rows and current receipts. A return to an
   older provider also requires authorization to resume legacy typed delivery.

With the selector absent and the migration finished, the delivery tick queues
notices for eligible legacy handoffs in the durable inbox. A malformed selector or an unfinished journal keeps Oversee wakes held.

General Staff inbox pointers default to off. To enable them, set
`inbox_pointer = true` under `[oversee]` in
`${XDG_CONFIG_HOME:-$HOME/.config}/agent-ops/config.toml`.
Each delivery pass can send one pointer for the eligible unread inbox notices
when at least one has yet to be notified. It uses the same pane checks as
division pointers. The `[inbox_cutover]` selector must be absent and the migration
journal must be clear.

## Verification

- Installed Agent Ops `574ba4c` returned the handoff ledger through
  `handoff list --json`. Installed help exposed standing orders and typed delivery.
- The disposable replays in `plugin/tests/test_handoffs.py` passed with installed
  `574ba4c` and checkout `a4b6b89`. With a fake Herdr transport, they check typed
  delivery and completion, the linked start command, and the saved run link.
  A checkout-only fixture verified inbox receipt and completion.
- The private Herdr and Codex replay in `tests/oversee_wake_smoke.py` checks
  queued follow-ups, draft preservation, and receipt deferral.
- The checkout fixtures in `plugin/tests/test_ready_work.py` check pickup without
  a timed run, stale records, live offload workers, garden findings, and repeated
  wakes. They also check that waiting plans and checks covered by an open
  decision brief or hold stay quiet.
