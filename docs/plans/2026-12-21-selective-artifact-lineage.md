---
kind: plan
status: implemented
created: 2026-12-21
last_verified: 2026-12-21
---

# Refuse stale results with selective artifact lineage

Pilot artifact lineage in one opted-in scratch workflow. Record the exact input versions each result consumed.
When an evidence branch changes, refuse dependent results until they are fresh and keep the other branch usable.
The pilot runs as a pure evaluator and a scratch replay. Existing scheduling, proofs, and admission keep their
current behavior.

## Agent Index

- **Kind:** plan
- **Status:** implemented
- **Read when:** reviewing or implementing the scratch artifact-lineage pilot.
- **Search terms:** artifact lineage, consumed version, selective invalidation, fork and join, stale verdict.

## Goal

Unit completion leaves artifact freshness unanswered.

The original workflow gap brief `b-20261218-0008-7f29` asks for a changed evidence branch, an unaffected branch,
and refusal of a stale downstream verdict. The artifact-lineage handoff `h-20261218-0011-36f6` scopes the work to
versions consumed by workflow units. The follow-up `b-20261221-0523-4b4d` calls for an isolated evaluator and
fork-and-join proof before considering integration.

Unit lifecycle checks whether dependencies finished. Plan readiness compares the acceptance contract and Git ancestry
with historical proofs. The verification runner executes checks at a candidate commit. All three checks can
succeed without showing which evidence bytes a verdict consumed. The build heartbeat addresses a separate question
about observed activity. See [unit lifecycle](../../plugin/scripts/agent_ops/units_lifecycle.py),
[plan readiness](../../plugin/scripts/agent_ops/division_ready_plan_units.py) and the
[verification runner](../../plugin/scripts/agent_ops/verification_verify.py).

## Architecture

One declared workflow binds every input to exact bytes.

The scratch harness supplies a fixed declaration for one plan and run. The declaration names each output by
`(run_id, unit_id, artifact_name)`. Each unit produces one named byte artifact and declares named input slots.
Each slot resolves to one producer key in the same run. Roots declare an empty slot set. A second plan or run
needs a separate declaration and snapshot. With no declaration the evaluator returns `out_of_scope` and leaves
ordinary behavior to the caller. An explicit declaration with missing evidence uses the rules below.

Each successful evaluation task emits one immutable receipt with these fields:

| Field | Meaning |
| --- | --- |
| Output key and attempt ID | The full producer key plus a unique attempt ID for that key. Together they identify one receipt. |
| Output digest | SHA-256 of the exact output bytes, encoded as lowercase hexadecimal. |
| Consumed inputs | One entry per declared slot, with the producer key, attempt ID and SHA-256 of the bytes read for that slot. |

The scratch harness takes inputs from one snapshot. It reads the immutable bytes stored under the selected fresh
producer receipts and checks them against the receipt digests before handing those same bytes to the task. It
captures the mapping before execution, then hashes and publishes the returned bytes on success. A failed task emits
no new receipt. A missing or mismatched producer payload makes its evidence unknown and prevents the dependent task
from starting.
Receipts describe successful evidence capture. The value inside a verdict artifact may still be a failing verdict.

One immutable snapshot holds the declaration, receipt history, bytes keyed by receipt ref, and the explicit current
selection per output key. On success, construct a new snapshot with the receipt, its immutable payload, and the
updated selection. Publish all three by replacing the harness's snapshot reference in one synchronous step. A failed
publication preserves the prior snapshot. Within a snapshot, each receipt ref has at most one payload. Keep old
receipts and payloads in the new snapshot up to the caps below. Evaluation and verdict use take the latest published
snapshot for the whole synchronous check and read.
Receipt IDs identify the exact reads. Producer key and digest establish content equality across attempts.
A Git SHA, path, timestamp, or completed unit ID supplies no artifact identity.

## Evaluate freshness from producers to consumers

Validate the declaration first. Reject duplicate unit IDs or output keys, duplicate slots, foreign-run or undeclared
producers, and self or multi-unit cycles. An invalid declaration or exceeded snapshot limit yields
`invalid_snapshot` and permits no use. Visit a valid graph in topological order and compute each output status once.
Keep a stable order for output keys and slot reasons so the same snapshot yields the same report.

For each output, validate its selected receipt and exact slot set, including duplicate entries. A missing selection,
dangling or foreign ref, repeated or conflicting selection, duplicate receipt ref, invalid digest, legacy receipt,
or missing lineage yields `unknown` for that key. Verify the selected receipt's payload digest. A missing, duplicate
or mismatched payload yields `unknown` too. Preserve duplicate rows for validation before building lookup indexes.
Follow the selected receipt's recorded input refs through receipt history. Each ref must resolve to exactly one
receipt for the slot's declared producer. The recorded digest must match that receipt and the bytes stored under
its ref. Apply the same receipt, exact slot set, and payload validation at every step, including an explicit empty
slot map at each root. If any required historical evidence is missing, ambiguous or malformed, mark the selected
consumer `unknown` before comparing current producers. Refuse a verdict whose recorded lineage fails this check.
A valid root with an explicit empty slot map is fresh. An absent map on a legacy root is unknown.
Ignore historical receipts that neither a selection nor a chain of recorded refs from a selection reaches, within
the snapshot limits.

Once the selected receipt and its recorded lineage pass validation, compare each recorded input with its current
producer:

| Current producer evidence | Effect on the consumer |
| --- | --- |
| Fresh with the recorded digest | That input matches, including when a new attempt produced the same bytes. |
| Fresh with a different digest | The consumer is stale. |
| Stale | The consumer is stale even when the producer's selected output digest still matches. |
| Unknown | The consumer is unknown unless another slot establishes staleness. |

For valid receipts, a known stale slot wins over unknown slots, and any unknown slot prevents freshness.
A result is `fresh` only when all slots match. Return the producer key and reason for each blocked slot.
A bad receipt remains unknown before comparison. Propagation follows declared edges even when a stale intermediate
still has the old bytes. Independent branches keep their results. The evaluator changes no selection or receipt.
A rerun advances the selection only when the scratch harness publishes a complete successful receipt.
An existing verdict can become fresh again if its selected inputs are fresh and match its recorded bytes.

At the scratch verdict read, require the exact requested receipt ref to be selected for the verdict key and its
status to be fresh in the same snapshot. Return the immutable payload checked against that receipt digest. Refuse stale,
unknown, out-of-scope, invalid, superseded or byte-mismatched evidence. This check applies only at the scratch
read. The pilot assumes a trusted local harness with complete declared inputs and immutable bytes.
Start with an empty scratch snapshot. Roll back by discarding it. No backfill, automatic rerun, on-disk ledger,
host installer, scheduler, merge gate, or install gate is part of the pilot.

## Scratch replay covers changes, missing evidence and recovery

Use a temporary directory from `pytest` for the scratch replay. Its files hold test bytes and assertions read back
through the fixture. Use a single process and in-memory snapshots. No live run, repository state, or host service
is needed. Use this exact workflow:

| Workflow unit | Output | Consumed slots |
| --- | --- | --- |
| evidence-a | evidence | none |
| evidence-b | evidence | none |
| draft-a | draft | `source` from evidence-a/evidence |
| draft-b | draft | `source` from evidence-b/evidence |
| review | verdict | `left` from draft-a/draft and `right` from draft-b/draft |

1. Publish all five receipts and read the accepted verdict. Publish a second evidence-a attempt with identical
   bytes. Both drafts and the verdict stay fresh and the recorded input attempt remains the first one.
2. Change the evidence-a bytes and publish them. Draft-a and review become stale immediately. Draft-b stays fresh
   with the same ref, digest and bytes. Refuse the verdict although the draft-a output digest still matches
   review's recorded left slot.
3. Rerun draft-a using the new evidence bytes and publish changed draft bytes. Review is still stale. Rerun review
   with the selected drafts and accept its new verdict. Refuse the old verdict ref. Keep all receipts. In a
   separate replay, publish the same draft-a bytes from a fresh rerun and show that the old verdict becomes fresh.
4. Test each invalid evidence case separately. Cover absent, repeated and conflicting selections, dangling and
   foreign refs, duplicate receipt refs, invalid digests, legacy roots and consumers, and missing, extra or duplicate
   receipt slots. Cover historical refs that are absent, ambiguous, bound to the wrong producer, or digest mismatched.
   In a separate replay, publish and read a verdict, then publish a fresh draft-a attempt with identical bytes.
   With intact history, confirm review still records the original draft-a ref and the verdict stays fresh and readable.
   In copies of that snapshot, omit or corrupt the original draft-a receipt's `source` slot map. Keep the current
   draft-a fresh and its bytes identical. Verify review is `unknown`, the verdict read refuses it, and draft-b stays
   fresh with the same ref, digest and bytes. In another replay, rerun evidence-a and draft-a with identical bytes
   at both outputs. Have the new draft-a consume the new evidence-a receipt. Omit the original evidence-a receipt's
   slot map and verify the same outcome when review reaches that receipt through the original draft-a.
   Remove, duplicate or replace current and historical payloads. Verify dependent unknown states, verdict refusal,
   and fresh draft-b for each fault on the left branch. Check mixed stale and unknown slots for the stated precedence.
5. Reject self and multi-unit cycles, duplicate unit IDs and output keys, duplicate declared slots, and foreign-run
   and undeclared producers. Verify out-of-scope behavior with no declaration. Test every cap at its limit and one
   over, including the byte cap, and confirm overflow refuses use.
6. Show that a failed task emits no successful receipt and a digest mismatch blocks task start. Inject a failed
   publication and verify the prior snapshot is intact. Swap the stored verdict bytes and refuse them. Re-evaluate
   the same snapshot twice and compare the report and input bytes.

## Global Constraints

The pilot has no production callers or live state. Keep existing drafts and holds in place.

## Complexity budget

The docs dispatch adds one plan. The proposed pilot owns one new module, `agent_ops.artifact_lineage`, at
`plugin/scripts/agent_ops/artifact_lineage.py`. It owns typed declarations, receipt and snapshot validation,
freshness evaluation and the pure use check. It takes values and returns statuses and reasons. It imports the
standard library only and does no I/O. Keep the driver and byte capture in test fixtures. The future charter lists
`plugin/tests/test_artifact_lineage.py` and `plugin/tests/test_artifact_lineage_scratch.py` as module tests, with
zero production consumers and zero internal Agent Ops import edges.

Bound one snapshot to 8 output keys, 8 selection rows, 4 slots per declaration or receipt, and 24 declared edges.
Allow 32 receipt rows and 32 payload rows including history. Cap each payload at 64 KiB before hashing, for up to
2 MiB of payload bytes. Identifiers use at most 64 ASCII characters. Digests use exactly 64 lowercase hexadecimal
characters. Validate collection sizes before traversing entries. Reject the whole snapshot on overflow and preserve
it for inspection. Index receipts, cache each reached receipt's lineage validation by ref, and hash each checked
payload once per evaluation. Traverse graph keys and edges once after validation, with a sort for deterministic
reports.

| Item | Budget | Planned | Over by | Reason |
| --- | ---: | ---: | ---: | --- |
| New modules or packages | 1 | 1 | 0 | Own the evaluator and its value types together. |
| New external services or daemons | 0 | 0 | 0 | Run within the scratch test. |
| New protocols or wire formats | 0 | 0 | 0 | Use in-memory Python values. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Call the evaluator directly. |
| New runtime dependencies, systemd units and persisted state stores | 0 each | 0 each | 0 | The pilot needs no runtime activation. |
| New lines, nonblank | 748 | 748 | 0 | Count 155 for the landed evaluator, 89 for the landed unit 1 tests, 484 for the unit 2 scratch replay, and retain 20 for the charter. |

<!-- markdownlint-disable-next-line MD013 -->
Overseer approved over-budget items: agent-practice: 2026-12-21: "Granted: raise the plan ceiling from 420 to 748 and the artifact-lineage module cap from 400 to 728 for unit 2."

The approved unit 2 reserve rises from 100 to 484 nonblank lines. The evaluator and both test files total 728 nonblank lines.
Lead decision `b-20261221-0820-1591` and independent review `b-20261221-0819-cf07` bind the reserve to parent
`549fd0600688829a94d905c6fb21a26eede6c816` and scratch test blob `a976d5e99a0fc94707a89c390a38ca88367b88d1`.
Review by `2027-03-19`. Agent Ops verified both grant scopes.

- `plan-budget:docs/plans/2026-12-21-selective-artifact-lineage.md` under `b-20261213-1704-8cf7`.
- `limit-weakening:module.agent_ops.artifact_lineage.budget_lines->728` under `b-20261213-2136-2d1b`.

## Tech Stack

Use Python value types and pytest as described below.

## Library search

not needed: the standard library covers typed value records, topological sorting and SHA-256 through `dataclasses`,
`graphlib` and `hashlib`. The existing pytest suite provides temporary paths. The lifecycle and verification
modules answer completion and proof questions. Keep artifact comparisons in the new evaluator so those modules
need no dependencies on the pilot.

## Units

Both units of the scratch pilot shipped. Brief `b-20261221-0838-0d44` records the verified final merge
`531aeae22373a74d5949cce9d069b7621add182d` for handoff `h-20261218-0011-36f6`.

- Unit 1 shipped at `470244210176632d45a6a3eec0893e1cfa901f59` with receipt `v-20261221-0758-7ea2`.
- Unit 2 shipped at `9985a0147b44373bc58f99e88ff9a1608e1a345f` with receipt `v-20261221-0833-52f9`.

All predecessor holds and the hold in `b-20261221-0805-e3ad` remain in force. Production activation and live use
remain held. A later proposal to consume pilot evidence in production needs its own design and authorization.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| 1 | Validate and evaluate one immutable lineage snapshot | agent_ops.artifact_lineage | - | yes | `just test plugin/tests/test_artifact_lineage.py` |
| 2 | Replay the fork and join and refuse stale verdicts at use | agent_ops.artifact_lineage | 1 | no | `just test plugin/tests/test_artifact_lineage_scratch.py` |

## Acceptance contract

These checks are for the implementation. The docs dispatch runs documentation, plan lint and repository CI.

```toml
[[unit]]
id = "1"
title = "Validate and evaluate one immutable lineage snapshot"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_artifact_lineage.py::test_snapshot_contract"

[[unit]]
id = "2"
title = "Replay the fork and join and refuse stale verdicts at use"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_artifact_lineage_scratch.py::test_fork_join_replay"
```
