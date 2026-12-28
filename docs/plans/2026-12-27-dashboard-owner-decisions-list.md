---
kind: plan
status: draft
created: 2026-12-27
last_verified: 2026-12-27
---

# Put every pending owner decision in the dashboard

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** changing the dashboard owner queue, decision actions, or Claude presentation.
- **Search terms:** owner decisions, dashboard, priority, active slot, answer, close, defer,
  AskUserQuestion, decision receipts, owning-division wake.
- **Source:** owner direction `h-20261227-2346-ce59`, as relayed in dispatch
  `d-20261227-2350-28aa`.

## Goal

The web dashboard and terminal UI will let the owner answer, close, or defer any qualified pending
decision. The native decision ledger stays authoritative. Claude can still present one question
at a time while the dashboard makes the full owner queue available.

## Architecture

### Determine which decisions need the owner

`decision_queue._select` marks one row `active` in `decisions.json`. The waiting-decisions
snapshot already classifies other qualified rows as owner-required. The bottleneck is in the
live target: `decision_dashboard_store.DecisionStore` and the dashboard action adapter require
`active` for detail and answer. The overview also publishes a single `active_decision_id`.

Add a native eligibility predicate over one ledger snapshot. Require a unique, open,
qualified question with either owner-choice provenance or an owner-required disposition.
Apply the native owner-tier class and duplicate checks. Exclude answered, cleared, locally
disposed, tabled, stale-source, superseded, and lead-routed records. Open decision briefs must
match their current source. Dialog decisions must match the attested pane and dialog revision.
Age alone never removes a qualified question. An unavailable source produces an unavailable
or stale view. It cannot authorize a write. Use observed source data for the list and check
live sources for detail and commit. Avoid a Herdr scan per row.

Treat `active` as a presenter marker. Build the owner queue from all qualifying rows regardless of
that marker. Apply filters before paging and report the full matching count. Use the same order in
each dashboard view: owner-initiated decisions first, then other owner-required approvals, then
other owner choices. Within each band, sort by oldest creation time and then by decision ID.
Use the existing owner-origin signal and creation timestamp. Put unknown timestamps last
within their band. Label the bands “Owner requested,” “Owner approval,” and “Owner choice.”
These labels describe the order and confer no authority.

Keep the four-tier triage view in `agent-ops decisions dashboard` and the historical inventory in
`agent-ops decisions list`. Give the latter a clear “deferred” status for tabled rows. Share the
owner-queue ordering with any owner-only projection of the triage view.

### Present the same queue in the browser and terminal

Make Decisions open on the owner queue. Each row shows the question or title, owning division,
priority, and age. Allow division and text filtering and navigation across every page.
Use the same ordered list on “Waiting on you.” Keep holds on their existing action path and
open each decision by its own ID. Retain `active_decision_id` for older readers during rollout.
Current clients use the selected row ID.

Detail shows the source context, proposed action, consequence, recommendation, and current
options. Use the qualified recommendation and attested option IDs and labels. Show a
free-text reply even with options present. The owner chooses one option or enters a reply.
Show the action target and require confirmation for Close and Defer. Keep the draft bound
to the decision ID and reviewed revision through polling. On conflict, preserve the draft,
show the refreshed decision, and require fresh confirmation. After commit, refresh the list
and show the receipt and routing status. Use arrow navigation and Ctrl actions in the TUI.

### Commit through the native decision paths

Use the existing dashboard action endpoint and request-status lookup for all three actions.
The HTTP gateway derives owner authority from the authenticated identity and existing action
capability and origin checks. The TUI uses the same gateway. Neither a supplied role nor
a presenter response grants dashboard authority. Require the decision ID, expected revision,
and request ID.

The web and TUI map Answer, Close, and Defer to `POST /api/v1/actions`. Send
`request_id`, `kind`, `target_id`, `expected_revision`, and `input`. Use exactly one
input field per action:

| Kind | Input | Receipt state |
| --- | --- | --- |
| `decision.answer` | `choice_id` or `reply` | `recorded` |
| `decision.close` | `reason` | `closed` |
| `decision.defer` | `reason` | `deferred` |

Live detail advertises the permitted kinds in `allowed_actions`. Keep the existing receipt
fields `request_id`, `kind`, `target_id`, `committed_at`, `result_id`, and `state`. For
these actions, `result_id` is the native decision ID. The status endpoint
`GET /api/v1/actions/{request_id}` returns that receipt and `routing_status`. Use the existing
`invalid_input`, `forbidden`, `unknown_target`, `stale_revision`, `already_decided`,
`key_reused`, and `source_unavailable` errors for malformed input, missing authority,
missing targets, changed revisions, terminal targets, conflicting replays, and unreadable
sources respectively. A refused request creates no receipt.

Load the live decision and current source under the ledger lock, with the
decision lock taken before any brief lock. Only authoritative, current rows can be changed.
A revision covers the identity, source content and revision, provenance, attested choices, and
lifecycle state. Exclude presentation, delivery, and age fields. Include a durable change
marker so a form opened before a defer and reopen cannot be submitted after reopen.

- **Answer** records the exact nonblank reply or resolves the choice ID to its current label
  under the lock. Use `decision_answer_record.record_answer` for the canonical owner ruling and
  its approval evidence. Record authenticated owner attribution and the dashboard request
  reference. Clear the presenter marker. Remove the row from the queue immediately. Keep
  the existing answer delivery and brief acknowledgement lifecycle.
- **Close** means the owner cancels the pending question. Require a nonblank reason and
  confirmation. Put the owner, reason, time, and revision on a separate closure receipt
  and mark the row cleared. Use `decision_authority.py` for the owner check and the brief
  resolution rules. Preserve the evidence and class checks of the existing authority
  `decisions close` command for closures that claim an approval. Dashboard cancellation
  grants no approval, resolves no separate hold, and enters no answer. For a brief,
  persist the closure and a pending brief-resolution obligation together. Reconcile the
  exact source brief idempotently before reporting closure delivery. If the brief
  changes, surface the conflict for the division. A dialog close retires only the reviewed
  revision and leaves the harness prompt for its division to handle.
- **Defer** uses the `decision_table.py` table semantics for the current owning desk.
  Resolve the desk on the server from the verified source's owning division. Recheck the
  canonical division and desk configuration under the write checks. Refuse with `forbidden`
  if the division has no current matching desk and with `stale_revision` if source ownership
  changed after review. Require a reason and confirmation. Persist `tabled`, `tabled_desk`, reason, and owner receipt.
  Clear the presenter marker and remove the row from the pending list. Show it in a
  Deferred view. The existing `decisions reopen --desk DESK` path restores otherwise eligible rows.
  Deferral neither grants approval nor sets a deadline. Division notification describes
  the pause and supplies the decision ID for later review.

Commit the native row, action receipt, and any outstanding routing obligation in one
ledger write. An identical request replay returns the original receipt even after archival.
Reject request ID reuse with a different payload. Treat concurrent answers, closes, and
deferrals as competing state transitions. Only the first valid commit wins. An unavailable or
corrupt ledger cannot be treated as an empty queue.

Store a `dashboard_dispositions` entry keyed by request ID for each Close or Defer. Include
the action kind, reason, actor, owning division, and source revision, with fields for pending
brief resolution, handoff ID, and acknowledgement. Have `decision_queue.tick` reconcile
those entries before ordinary routing, independently of presenter availability. For a row
still closed or tabled by such an entry, skip ordinary unanswered-question review and
recovery routing. After reopen, normal review may resume for a current source. A pending
defer notice must still describe the historical action and expose the current state.

Answers reuse `decision_routes.route_dialog` and its normal handoff and acknowledgement.
Close and defer use `decision_routes.route` with separate deterministic purposes and a durable
action identifier. Send the result to the owning division through the existing handoff and
wake delivery path. Keep answer and inspection receipts distinct when a dialog previously
had an inspection route. Treat reply and reason as quoted data. Respect pause and retry
behavior. A crash after handoff creation must allow reconciliation by the same deterministic
handoff key. A reopened question may be deferred again with a new receipt and handoff.
Track recorded, routed, and acknowledged per action, so an earlier receipt cannot pick up
a later action's delivery status. A successful commit can report routing pending.

## Keep Claude presentation compatible

Keep `decision_queue.active`, `decisions next`, `route-question`, and the managed Claude
`AskUserQuestion` flow with the hidden decision ID in `metadata.source`. The queue keeps one
active presenter item and advances it after a committed disposition. A busy, absent, or
blocked presenter leaves the dashboard queue usable. When dashboard action changes a presented
row, a late Claude response must revalidate the ID, source, and state. It may recognize an
identical recorded answer as a replay. It cannot overwrite an answer or revive a closed or
tabled row. Preserve CLI evidence checks when a staff caller records an inactive question's
prior ruling. Dashboard owner identity authorizes a direct reply under the live checks above.

## Tech Stack

Extend the existing Python dashboard HTTP service and terminal client, browser JavaScript,
and file-backed decision store. Keep the current authentication and native handoff service.

## Global Constraints

The native decision ledger owns lifecycle state. Both clients use the same action contract.
Keep implementation inside the following charters.

### Keep reads, mutations, and delivery in their chartered modules

Paths below under `plugin/scripts/agent_ops/` use the ownership in
[`agent-practice-sprawl.toml`](../../agent-practice-sprawl.toml).

| Charter | Files and responsibility |
| --- | --- |
| `agent_ops.decisions` | `decision_records.py` owns eligibility and lifecycle. `decision_briefs.py` locks and verifies live briefs. `decision_answer_record.py` writes canonical answers. `decision_authority.py` owns cancellation authority and brief closure. |
| `agent_ops.decision_dashboard_actions` | `decision_dashboard_store.py` verifies live sources under the decision lock and persists mutations with private `decision_dashboard_receipts.py`. |
| `agent_ops.decision_queue` | `decision_queue.py` selects the presenter item and reconciles routing. `decision_routes.py` owns handoff creation. `decision_table.py` keeps CLI table and reopen behavior and delegates the row transition to the native decisions module. |
| `agent_ops.decision_commands` | `decisions_cli.py` retains CLI orchestration and presenter/staff checks. |
| `agent_ops.list_views` | `decision_dashboard.py`, `decision_dashboard_classify.py`, `decision_dashboard_signals.py`, and `decision_dashboard_render.py` own read-only grouping, ordering and display. `decision_list_view.py` formats inventory. |
| `agent_ops.dashboard_snapshot` and `agent_ops.dashboard_projection` | `dashboard_snapshot_live.py` joins native owner eligibility to observed rows. `dashboard_snapshot.py` exposes list counts. `dashboard_snapshot_rows.py`, `dashboard_row_projection.py`, and `dashboard_snapshot_glance.py` project and page rows. |
| `agent_ops.dashboard_actions` and `agent_ops.dashboard_http_app` | `dashboard_actions.py`, `_dashboard_action_requests.py`, and `_dashboard_action_live.py` validate actions and call the native store directly. `dashboard_http_actions.py`, `dashboard_http_routes.py`, and `dashboard_http_details.py` expose authorized transport and paging. |
| `agent_ops.dashboard_tui` and `agent_ops.dashboard_web` | TUI data, render, action and form modules and `plugin/dashboard_web/` list, render and action code consume the HTTP contract. These clients write only through that contract. |

Share native eligibility with snapshot collection through the existing snapshot-to-decisions
dependency. Pass normalized eligibility into list projections to keep list views free of a
new decisions import. Share table mutations in the native decisions module to keep the
dependency pointing from the queue to decisions. The only durable writes are the decision ledger
under the native lock, the source brief via native resolution, and existing handoff and wake
records via queue reconciliation. Reuse existing module contracts and measure the changed
charters. If a budget or boundary change is necessary, take the measured delta through the
existing Sprawl approval path before implementation.

## Verify the owner flow

- Test multiple eligible rows with one active marker and with none. Verify the order and
  full counts across pages and filters. Cover aged but current questions, legacy rows,
  duplicate briefs, local dispositions, and unavailable or changed sources.
- Test web and TUI action parity with both choices and free text. Verify owner-only writes,
  revision conflicts, invalid choices, and same-key replay after archival. Race each action
  against Claude and another dashboard client. Compare persisted decisions and receipts.
- Test close and defer on briefs and dialogs, including reopen and a second deferral.
  Verify brief resolution retry after a partial failure, no approval or hold release on
  cancellation, and independent routing state for each receipt.
- Run the native queue with no presenter and with a paused division. Verify automatic
  handoff to the correct division, stable retry after interruption, and delivery and
  acknowledgement status. Verify that a prior inspection cannot absorb an answer.
- Exercise the deployed web and terminal flows against isolated equivalent ledgers. Start
  with three decisions, including one in Claude's active slot. Answer a second, defer the
  third, and close the first. Reopen the deferred item via the CLI. Verify each receipt,
  wake destination, and resulting queue. Run `just ci` and inspect the Sprawl report.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Move the existing dashboard transaction files into one new charter. |
| New external services or daemons | 0 | 0 | 0 | Use the dashboard service and decision tick. |
| New protocols or wire formats | 0 | 0 | 0 | Extend the existing action and receipt schema. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Use the live store adapter and projection. |
| New lines | Measured at implementation | Measured at implementation | 0 | Transfer the measured lines for the transaction files and their tests. |

The implementation dispatch measures its code and test changes against the existing charter
budgets and the 350-decision limit.

## Library search

not needed: the native ledger, HTTP action gateway, browser, and terminal clients already
supply storage, request handling, and input controls.
