---
kind: feature
status: active
date: 2026-12-20
last_verified: 2026-12-20
actors: [human, llm]
surfaces: [cli]
---

# Preview duplicate briefs and handoffs before consolidation

Run `agent-ops consolidate --division NAME` to preview groups of open briefs and handoffs that share a cause. It
shows which record each group would keep. Add `--apply` to change records. Garden upkeep adds the
preview when upkeep is enabled.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-20
- **Read when:** a division has many copies of one brief or handoff, reading the `## Consolidation (report only)`
  digest section, or `consolidate` exits 1 on an unreadable merge-hold store.
- **Search terms:** consolidate, consolidation preview, duplicate briefs, duplicate handoffs, cause key, survivor,
  projected, report only, merge-holds.json unreadable, garden upkeep.
- **Relates to:** [Bounded leader context](bounded-leader-context.md) for garden upkeep, [merge
  holds](merge-holds.md) and [division pause](division-pause.md). For the design, see [the consolidation
  plan](../plans/2026-12-20-garden-consolidation-and-filing-dedupe.md).

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.consolidate-cli` | Preview duplicate groups, apply consolidation and undo a receipt. | human, llm | cli |
| `feat.consolidate-garden` | Garden upkeep adds the same preview to its digest. | llm | cli |

## How to get to it

- `agent-ops consolidate --division NAME` takes a configured division name or short label, such as `agent-practice`
  or `practice`, and resolves a short label to the configured name. `--division` is required. An unknown name is not
  an error; it prints `No eligible duplicate groups.`
- `agent-ops garden` runs the same plan during upkeep and adds a `## Consolidation (report only)` section to the
  upkeep summary. The section appears only when upkeep is enabled.

## Driving it

1. Run `agent-ops consolidate --division practice`. With no groups it prints `No eligible duplicate groups.` and
   exits 0.
2. Otherwise it prints one count line per rule, such as `exact: 20 group(s)`, then one line per group:

   ```text
   agent-practice exact 3013df61c15d45f886207515: 3 → 1 projected (survivor h-message-7d26…, copies h-message-8a22…, h-message-ff5b…)
   ```

   The fields are division, rule, a 24-character key digest, the count of open records with that key, the projected count,
   the kept record and the copies.
3. The kept record is the oldest eligible record in the group. Equal times fall back to the record ID, so the same
   state always gives the same answer.
4. A group is printed only when at least two of its records are eligible. The first count includes ineligible records
   with the same key, so `3 → 2` means one copy would close. The survivor and one ineligible record stay.

5. Run `agent-ops consolidate --division practice --apply` to apply eligible groups. Save the receipt IDs it prints.
6. List receipts with `agent-ops consolidate receipts --division practice`. To reverse one group, run `agent-ops
   consolidate undo RECEIPT_ID`. Undo refuses to overwrite records that changed after consolidation.

## How filing handles duplicates

When filing an `info` brief, the CLI can update an open match with the same run and cause key. It leaves decisions
and blockers separate. Filing the same text twice adds no update. The original text and later updates are stored
as separate entries.

A matching open handoff can receive a dated update before delivery. New information after delivery starts a separate
record. Standing orders and handoffs linked to runs stay separate. Use `--no-dedupe` when filing a brief or handoff
that needs its own record.

## Which records are grouped

Each open brief or handoff gets a cause key from one of these rules, first match wins:

| Rule | Matches |
| --- | --- |
| `guardrail-dispatched` | A brief titled `Garden guardrail dispatched: SOURCE: FINDING`. |
| `ready-work` | A brief whose title starts with `Ready-work check` followed by a space. |
| `class-finding` | A `Class-Level Architecture Finding` handoff whose message names a repo and path. |
| `garden-escalation` | A `Garden escalation (` handoff whose message lists its L2 and L3 entries in full. |
| `exact` | Any other brief or handoff. Severity, repo and the handoff linkage fields are keyed as-is, so records that differ there never group. Title, summary and message text are keyed with whitespace, case, commit SHAs, numbers and the repo path normalized away. |

Some records never get a key: briefs with `gate: pass` or `gate: fail` in the title or summary, handoffs that read as
an owner answer, request or directive, legacy repo-wide Sprawl debt handoffs, and class or escalation handoffs whose
message cannot be parsed.

## Records a preview never proposes to close

A keyed record still stays out of a group's copies when any of these holds:

- It is a brief with severity other than `info`, a hold, or a run ID.
- It is a handoff with linked runs, a standing order, a `source` field, or an ID that appears in more than one
  handoff file.
- Its division is listed in `paused-divisions.json` or `preempted-divisions.json`.
- Its ID is protected: an open merge hold's key or source, a decision's `*_receipt` value or semantic-key ID, or the
  `after_handoff` of an open handoff.
- It was created less than one hour ago.

## Gotchas

- An unreadable merge-hold store stops the preview instead of dropping hold protection. A file that is not valid
  JSON, is not a JSON list, has a row the merge-hold store would reject, or repeats a hold ID, makes `consolidate`
  print `agent-ops: <path> is unreadable; fix or remove it.` and exit 1. Garden keeps running and prints
  `Consolidation preview unavailable (<same message>)` in the digest. A missing or empty file means no holds.
- Hold sources default to `cli`, matching the merge-hold store, so an open hold without a source protects a record
  whose ID is `cli`.
- The installed CLI may predate this command and reject `consolidate`. Run `plugin/scripts/agent-ops consolidate`
  from the repo until a reinstall.

## Verification

- `plugin/tests/test_consolidate.py` covers the count and projection lines with no writes, gate and held briefs,
  legacy handoffs, owner handoffs, division filtering in the CLI, and the hold reader matching and failing closed
  like the merge-hold store.
- On 2026-12-20, `plugin/scripts/agent-ops consolidate --division practice` printed 24 groups for `agent-practice`
  from live state. Against a scratch `XDG_STATE_HOME` it exited 1 on a `merge-holds.json` of `{bad`, and printed `No
  eligible duplicate groups.` for an unknown division.
