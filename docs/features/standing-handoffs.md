---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-11
---

# Standing handoffs

Use a standing handoff to give a division a build order and follow its ticked runs
until the order is complete.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Read when:** delivering a standing order or checking its linked runs.
- **Search terms:** handoff list, typed delivery, standing order, run link, completion.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.deliver-standing-order` | Queue, deliver, and inspect a standing handoff. | human, llm | cli, tui |
| `feat.link-handoff-run` | Link a ticked run and mark the order complete. | llm | cli |
| `feat.follow-up-on-handoff` | Wake a desk when an investigation closes or its review is overdue. | human, llm | cli, tui |

## How to get to it

Run `agent-ops handoff list --division DIVISION --json` to inspect an order, its
delivery and completion times, and its linked run IDs. Add `--all` for completed
orders.

## Driving it

1. From an orchestrator session queue the order with
   `agent-ops handoff add DIVISION TITLE MESSAGE --run 8h`. Save the printed handoff ID.
2. Run `agent-ops handoff deliver --division DIVISION` to type the handoff into the
   recipient's Herdr desk. Check the delivery time in `handoff list`. The typed
   message tells the recipient which ID to reuse.
3. From the receiving division, use the supplied
   `agent-ops start 8h --title TITLE GOAL --plan PLAN --tick --handoff ID` command
   with the approved plan. Confirm that the order lists the new run's ID.
4. When the order's work is done, run `agent-ops handoff done ID`. Confirm its
   completion through `handoff list --all`.

## Gotchas

Typed delivery records receipt and leaves the order open. A new run needs an
open handoff ID. An active linked run suppresses reminders while it runs.

The checkout adds opt-in `--inbox` and `handoff ack ID` for receiving leads.
Inbox acknowledgment records receipt and leaves completion to `handoff done`.
The installed provider checked below exposes the typed delivery flow.

## Follow up after a blocker

Queue the next check before ending the turn. Use the investigation handoff ID
as the dependency, and name the existing blocker or decision in the action.

```sh
agent-ops handoff add DIVISION "Review the runner receipt" "Check the receipt and update the existing blocker." --after INVESTIGATION_ID
```

The next normal delivery tick can wake the receiving desk after the dependency
closes or after 30 minutes, whichever comes first. A working or blocked desk
keeps the follow-up queued. Use `agent-ops divisions --report --refresh` to see
the queued action and dependency. Use `agent-ops handoff list --division DIVISION`
to read the action. Closing the follow-up cancels its wake.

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

With the selector absent and the migration finished, the candidate uses legacy
delivery. A malformed selector or an unfinished journal keeps Oversee wakes held.

## Verification

- Installed Agent Ops `574ba4c` on omarchy-main returned the handoff ledger through
  `handoff list --json`. Installed help exposed standing orders and typed delivery.
- The disposable replays in `plugin/tests/test_handoffs.py` passed with installed
  `574ba4c` and checkout `a4b6b89`. With a fake Herdr transport, they check typed
  delivery and completion, the linked start command, and the saved run link.
  A checkout-only fixture verified inbox receipt and completion.
- The private Herdr and Codex replay in `tests/oversee_wake_smoke.py` verified
  the queued dependency in the division report, deferral while the desk was
  working, and one wake after it became idle.
