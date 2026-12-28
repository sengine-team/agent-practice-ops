---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-19
---

# Decision routing

Use the decision queue to route a current question to its owning division, bring a
qualified choice to the owner, and track acknowledgment of the answer.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-19
- **Read when:** reviewing a Herdr question or recovering delivery of an owner answer.
- **Search terms:** decisions list, decision tick, review recovery, acknowledgment.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.inspect-decisions` | Inspect questions, ownership, and receipts. | human, llm | cli, tui |
| `feat.recover-decision-review` | Route a current question or recover a stalled review. | llm | cli, tui |
| `feat.acknowledge-decision-answer` | Verify, answer, and track receipt of the answer. | human, llm | cli |

## How to get to it

Open **Decisions** in the web dashboard or terminal UI to see the full qualified owner queue.
Owner-initiated decisions appear first, then other owner-required approvals, then other owner
choices. Within each group, the oldest decisions appear first. Terminal users can use the arrows
to select a row, Ctrl+N/P to page, and Ctrl+O to review it.

Review the exact question and select **Answer**, **Close**, or **Defer**. An answer can use an
offered choice or free text. Close cancels the question and requires a reason. Defer requires a
reason and tables the question under its owning desk until that desk is reopened. Confirm the
action and check its receipt. If the source changes before confirmation, review it again before
submitting. The dashboard requires owner authority for these actions.

From a division leader or General Staff terminal run `agent-ops decisions list` for
recorded decisions and receipts. Run `agent-ops decisions scan` for the current Herdr
dialogs and open decision briefs. `agent-ops decisions next` shows the qualified owner
question when one is active. `agent-ops decisions table ID --desk DESK` parks that
question so another qualified question can take the single active slot.
`agent-ops decisions reopen --desk DESK` returns every question tabled under that desk.

The scan skips question dialogs on General Staff's own pane. One unread
decisions-scan notice covers all open briefs awaiting review.

## Driving it

1. Run `agent-ops decisions tick` to observe current dialogs and route pending answers.
   Check the review handoff against the repository's configured division. If the
   owning lead is unavailable, inspect the parent or General Staff recovery receipt.
2. Compare the current question or brief with `agent-ops decisions verify ID`. Confirm
   the evidence and scope before qualifying an owner question. For a claimed approval
   gate, cite the owning lead's review of existing authority and equivalent routes that
   preserve the required evidence. The tick sends authorized routes back to the lead
   and keeps unverified or technically unavailable routes in division review. A remaining
   action enters the owner queue only with a cited binding owner basis. Use the current
   ID when the dialog changes. The installed `oversee` skill lists the qualification options.
3. From the owner or General Staff session, verify the current revision again and
   record the actual owner answer with `agent-ops decisions answer ID ANSWER`. Follow
   the receipt in `decisions list`. For an answer routed from a decision brief,
   the receiving lead uses `agent-ops handoff done HANDOFF_ID` to acknowledge the
   routed work. A subsequent tick resolves the brief.
4. To hold a qualified question until the owner reopens its desk, run
   `agent-ops decisions table ID --desk DESK` from the General Staff desk. The
   question keeps its qualification and evidence, leaves the active slot, and is
   not asked again. Another qualified question can become active. Run
   `agent-ops decisions reopen --desk DESK` when the owner reopens that desk.

When closing a brief for an owner-tier action, cite the answered decision ID with
`agent-ops decisions close BRIEF --class CLASS --evidence ID`. You can also cite a
brief that the owner answer record names as ruling evidence for that class.
Both references work after Garden archives the answer. Verify that the ruling
covers the action before reusing it.

## Expired Monitor cleanup

The owning division lead handles expired Monitor records after verifying zero
live pane or session bindings, zero workload and units, ledger-only effects,
and no explicit hold. General Staff routes the review to the lead using a normal
handoff. The lead rechecks the evidence before ending any exact run ID and records
the checks and disposition in a division info brief. Runs with live bindings,
workload, units, or consequential effects stay with the owner.

If an unanswered owner brief claimed the former blanket reservation, put its
decision ID on its own line in the lead's info brief. After verifying each
condition, add this line to the info brief.

```text
expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false
```

Include the absolute repo path when the old brief came from another division.
General Staff verifies the scope and runs
`agent-ops decisions local ID INFO_BRIEF --scope expired-monitor`. This records
the local disposition, removes the question from the owner queue, and resolves
the old brief on the next tick. The command changes decision records only.
Previously recorded owner replies keep their existing handoffs.

## Gotchas

When a pane is working or is showing a question in its own division workspace,
the tick skips Oversee review recovery for that pane. A question that still
needs recovery can generate one Oversee recovery handoff for the same prompt
and pane, even if Herdr reports it again with a new revision.

The queue preserves prior revisions and receipts. Obsolete review handoffs stay in
history and are skipped during delivery and stalled-handoff scans. If an
acknowledged dialog returns and blocks its division lead, the tick routes the
stale-dialog check to Oversee or an available parent division. When the dialog
clears, pending stale-dialog checks stay in history and delivery skips them.
When Oversee's Codex pane shows a single queued follow-up question in its composer footer, the
scanner leaves the owner brief in the queue without routing the footer as a new
dialog. Open questions and separate blocking dialogs still follow normal routing.
A delivery receipt shows that a lead received the work. For a decision brief, check the acknowledgment
before treating the brief as resolved.

A decision brief filed by the owning division lead stays in that division's
ledger. The next tick records the lead review without adding a new inbox notice
on that same desk. Briefs from workers, other divisions, and chat sessions still
queue the lead's inbox notice. General Staff still reviews the brief after the
lead grace window.

## Verification

- The isolated decision CLI replay covers the four Sys Monitor IDs, plus
  three analogues from other divisions. It checks
  division evidence, retires the superseded brief, and keeps a separate owner
  decision eligible.
- A disposable Herdr replay used the captured Oversee pane and verified brief
  `b-20261211-0340-dd0d`. Three ticks on changing tool output produced zero
  unknown-dialog routes for the queued question. A separate unknown prompt
  produced one route while the same brief stayed active.
- `decisions list` returns the decision ledger. Obsolete review receipts are kept
  and skipped.
- `plugin/tests/test_decision_queue.py` holds the isolated question and brief
  replays. `plugin/tests/test_wake.py` holds the obsolete receipt replay.
