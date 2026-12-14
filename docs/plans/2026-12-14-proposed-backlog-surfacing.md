---
kind: plan
status: draft
date: 2026-12-14
last_verified: 2026-12-14
level: I1
---

# Surface Proposed intake backlog items

Garden will show Proposed requests that have waited seven calendar days. Intake will ask the owner once per request and route the decision to Oversee.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-14
- **Read when:** implementing owner handoff h-20261214-1032-64a0 or changing Proposed intake triage.
- **Search terms:** Proposed requests, aging backlog, Intake ready, garden, division health, owner decision briefs, deduplication.
- **Relates to:** [garden comms and chat](2026-12-14-garden-comms-chat.md), [garden follow-ups](2026-12-14-garden-followups.md).

## Goal

Make aging Proposed requests visible to each division and let the owner decide their next step once.

## Architecture

Intake owns the request data.

Garden reads that data on the existing schedule and writes findings to the division digest. The division health report reads the digest.

Intake sends decision requests through the Agent Ops brief store.

## Tech Stack

Use Intake's Python CLI, the existing Agent Ops subprocess runner and brief store, and both repos' pytest suites.

## Global Constraints

Keep the first proof in isolated state. Only the owner accepts a proposal. Keep the existing build authorization, scheduler and decision records. Verify installed copies before activation.

## Morning Brief audit

On December 14, the Intake CLI returned 173 Proposed requests. Of those, 139 were at least seven calendar days old.

The read-only audit used `ready --repo <path> --json` for each checkout. It kept request rows whose state was Proposed. It estimated age from dated filenames because the current JSON has no filing-date field.

| Owning division | Proposed | Seven days or older |
| --- | ---: | ---: |
| Series Engine | 130 | 125 |
| `pdomain` | 28 | 5 |
| Household | 8 | 8 |
| Agent Practice | 7 | 1 |

The scan covered 156 configured division repos. It queried 142 original or sidecar checkouts with a `docs/` directory.

Three checkouts initially failed on unclosed fences in eight pages. A scratch replay omitted those pages after verifying they had neither a work graph heading nor a request state. The replay found zero additional Proposed requests in those checkouts.

Records without graph nodes remain outside the audit. Morning Brief entry `b-20261214-1037-e47b` links the private item list and errors for division triage.

## How a proposal reaches the owner

1. Intake returns the request ID, title, location, request state, and filing date through `ready --json`. Add date extraction to its existing graph loader. Use the explicit creation date first, then the existing dated filename. Missing, invalid, or future dates produce an unknown-age finding. Edits and checkout timestamps do not change age.
2. Garden compares the filing date with the scan's UTC date. Include requests aged seven days or more, and report unknown ages separately. Keep open Proposed requests visible while awaiting a reply. Exclude Deferred, Rejected, and Accepted requests. Also exclude requests with a recorded owner disposition when the source update is still pending. Blocked implementation tasks do not change a request's eligibility.
3. After filing or grooming a proposal, Intake queues a decision for Oversee. The brief contains the request ID, owning division, repository, source location, title, age when known, and the options **Accept for build**, **Investigate**, and **Reject-Defer**. Filing and grooming can route a new request immediately. For existing work, begin with a bounded, oldest-first review by division. The full audit remains available as briefs enter the queue in batches.
4. The division lead records the owner's answer on the source request. The lead closes the linked brief through the authorized decision flow. Acceptance changes the request to Accepted. A build still needs normal authorization. Investigate records a read-only next step. Reject-Defer records the specific choice and any revisit condition. An open brief stays answerable. A closed brief preserves the answer. An owner-initiated revisit uses the existing record.

## Units

Ops units use this repo's Sprawl charter.

Before starting `ops-garden`, pin the `intake-ready` revision and verify its JSON fixture. Intake owns this prerequisite, so it sits outside the Ops unit table. Garden activation also requires the installed Intake copy to return that contract.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| ops-keyed-brief | File one decision per request in the Oversee queue | agent_ops.divisions | - | yes | `just test plugin/tests/test_divisions.py` |
| ops-garden | Scan eligible repos and publish a grouped backlog finding | agent_ops.garden, agent_ops.divisions, tests.garden | ops-keyed-brief | no | `just test plugin/tests/test_garden.py` |
| ops-health | Show the backlog in division health using the garden digest | agent_ops.division_status | ops-garden | no | `just test plugin/tests/test_division_status.py` |

## Intake units

Launch these units from the Intake repo under its Sprawl charter. Compile the Intake run's own units there.

| Unit | Sprawl module | Prerequisites | Check |
| --- | --- | --- | --- |
| intake-ready | intake-cli | None | `just test-intake-cli` |
| intake-route | skills | intake-ready and ops-keyed-brief | `just ci` and queue replay |

### Intake readiness and routing

Keep the current JSON buckets and add the filing-date field to request rows. Test dated scaffolds, older filename-only requests, undated requests, and the existing Proposed and Deferred classification.

Use request rows only. A proposal with several tasks still gets one brief. Keep the original graph ID, including its original namespace, across title edits, moves, and worktrees.

In `collect-requirements`, route after the saved record passes validation. In `groom-backlog`, route newly eligible records and the bounded backlog batch. In `run-intake-backlog`, route parked Proposed requests before compilation.

All three use the same instructions, Intake query, and keyed Ops command. Pass record text as argument values. If the CLI or authority is unavailable, report the affected IDs for the lead to retry.

### Agent Ops decision storage

Add an optional keyed filing mode to `agent-ops brief add`. Use `intake-proposed:<original graph request ID>` as the key. Read the entire ID from Intake, including its namespace. If a move requires a new graph ID, the lead must link it to the original key before routing. Test a move between repos and a changed ID linked to the original key. Both must return the existing brief.

Store keyed decisions in the canonical Agent Practice queue. Oversee reads them through `brief list --for-oversee`. Persist an optional source-division field distinct from the queue division. Keep it in the archive and expose it in Oversee and division health. Garden resolves the current owner from the scanned repo.

Use the existing division-file lock for lookup and insertion. Under that lock, check live, resolved, and archived rows before adding a key. Preserve the key on resolution and archive. Return the existing brief ID on retry. Wake the receiving desk only on insertion.

A title edit, two simultaneous callers, a crash after the write, or a later archive must all leave one owner question. Retain keyed records in the existing archive. Test a concurrent pair and an archive followed by a retry. Check that an ordinary worker result and an older unkeyed brief still work.

Before backfill, account for existing linked owner decisions and briefs. Verify the source link before associating them with a key.

### Garden and division health

Use the existing division repo resolver, explicit repo scope, and sidecar handling. Include all configured division repos in the default backlog pass. This includes a repo with no recent run. Keep the existing scope of the unrelated Sprawl and Docs scans. Check each canonical checkout once and preserve its owning divisions. Include graph-backed issue paths, such as Book Workbench's `docs/issues/`.

Use the installed Intake command with its existing dependencies and a bounded subprocess timeout. A checkout load failure produces an unavailable finding for its division. Other checkouts continue. Keep a bounded worker pool and verify the full pass fits the existing garden schedule. Batch only where errors remain attributable.

Feed the CLI result through garden's per-repo scan and existing per-division digest. Give the summary a stable prefix and count. In full output, list ID, title, age, repository, and division in oldest-first order with a stable ID tie-break. Keep the routine digest bounded and point readers to the full output.

Escape line breaks and Markdown-sensitive data. Reuse the brief history to exclude resolved owner dispositions. Garden reports the backlog without filing decision briefs.

Update `agent-ops divisions --report` to retain the backlog summary in the division preview. Do this when other findings fill its two slots. Read the garden digest and show its freshness. This command keeps its current fast path.

Test missing and stale digest data, an inactive repo, a sidecar with duplicate paths, the six- and seven-day boundary, a Deferred request, and a failed CLI read. Check that repeated scans create zero briefs and that the full output keeps the affected rows.

## Integration order and rollback

The comms and chat plan owns edits to `garden.py`, `garden_scan.py`, and `test_garden.py`. Its escalation also reads general findings. Planning commit `2583e1a` already puts the follow-ups plan in this dispatch base. Its proposed implementation changes the garden, division brief, and test modules again.

Land the companion garden and escalation work before the follow-up repeat-budget and grant-filtering work.

Rebase these Ops units after those changes. Keep backlog rows out of repeated infrastructure escalation and guardrail dispatch.

The Intake data-unit can proceed in its own repo. Verify its installed copy in an isolated prefix. Verify that copy and the keyed Ops command together before enabling the Intake routing instructions or the garden consumer. Run `just ci` in each repo.

Replay one new request from capture to Oversee. Close its decision. Rerun capture and grooming. Check the next garden and division reports.

If rollout fails, revert or disable the consumers first. Keep keyed brief history and owner answers available for retry.

## Grants and decisions

The seven-day UTC threshold, immediate routing for newly filed items and bounded backfill are proposed defaults. Owner decisions on individual requests remain separate from approval of this plan.

The baseline comes from `agent-practice-sprawl measure --json`. Ops `18b9fd5` is the Ops Sprawl measurement revision, and Intake `2cd74c4` is the Intake Sprawl measurement revision. The companion limits below are planning assumptions. Verify landed caps and remeasure after both companion implementations. Estimates include tests as charged to their declared modules.

| Repo and module | Measured | Current cap | Planned predecessor cap | Added estimate | Target cap |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ops `agent_ops.garden` | 523 | 530 | 1040 | 115 | 1155 |
| Ops `agent_ops.divisions` | 1416 | 1416 | 1470 | 140 | 1610 |
| Ops `tests.garden` | 261 | 261 | 785 | 75 | 860 |
| Ops `agent_ops.division_status` | 778 | 820 | 820 | 35 | 820 |
| Intake `intake-cli` | 3352 | 3450 | 3450 | 85 | 3450 |
| Intake `skills` | 230 | 244 | 244 | 25 | 269 |

Before a build run starts, record the plan budget grant for this path. If the fresh measurement confirms them, request exact limit changes to 1155 for `agent_ops.garden`, 1610 for `agent_ops.divisions`, 860 for `tests.garden`, and 269 for Intake's `skills`. Record and verify each `limit-weakening` receipt in its owning repo. Use the division lead and independent expert route where verified authority covers the scope. Escalate any scope outside that authority. Record grants at build admission.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | ---: | ---: | ---: | --- |
| New modules or packages | 0 | 0 | 0 | Use existing boundaries. |
| New external services or daemons | 0 | 0 | 0 | Use the existing garden schedule and Oversee queue. |
| New protocols or wire formats | 0 | 0 | 0 | Extend existing JSON output and brief fields. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Use the CLI, subprocess runner and brief store. |
| New lines, estimated | 500 | 475 | 0 | Includes source, tests and skill updates. |

## Library search

Not needed: Intake already parses the graph. Ops already runs subprocesses, resolves divisions and stores briefs under a lock. The change uses existing dependencies and import edges.
