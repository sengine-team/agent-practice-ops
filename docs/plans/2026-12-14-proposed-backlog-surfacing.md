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

The scan covered 156 configured division repos. Of 142 original or sidecar checkouts queried, 139 returned usable results and three returned graph errors.

`series-engine` returned six unclosed-fence errors. `mpfb-extended` and `mpfb-extended-pose-joint-repair` returned one each. Series Engine owns the first checkout, and Local Generation Services owns the other two. A scratch replay excluded the eight malformed pages after checking them for work graph headings and request states. It found zero additional proposals. The normal scan must still report all three checkouts as unavailable until their source graphs load successfully.

Records without graph nodes remain outside the audit. Morning Brief entry `b-20261214-1037-e47b` links the private evidence. Use the item IDs, titles, ages and divisions in `proposed-backlog-2026-12-14.tsv` and the original diagnostics in `audit-gaps.json` for the isolated replay.

## Scan and route the measured backlog

Keep the seven-calendar-day UTC threshold for the first rollout. It surfaced 139 of 173 requests in the snapshot and left 34 younger requests below the cutoff. Report a count and a link to the full list per division. The full output must hold all 139 aging rows in the replay, including all 125 from Series Engine. Keep the per-checkout errors visible alongside the counts and mark incomplete division coverage.

Budget the recurring intake scan for at least 142 checkout queries. Use four workers and start with a 15-second timeout per checkout. At the audit size, that allows 36 waves and nine minutes of subprocess time if every call reaches its timeout. Measure actual time with the replay and verify the combined sweep fits the 25-minute service timeout on the 30-minute refresh schedule.

Allow up to five open backfill decisions per owning division. With empty queues and all 139 rows still eligible, Series Engine, Household and `pdomain` can each file five. Agent Practice can file one. That leaves 123 visible in the digest for later batches. On each grooming pass, fill the free slots oldest first from the division's current eligible list. A rerun with a full batch leaves those decisions in place. A closed decision frees a slot for that division. The canonical Oversee queue retains the source division, and each division lead handles its own backfill. New filings keep the immediate routing rule.

## How a proposal reaches the owner

1. Intake returns the request ID, title, location, and request state through `ready --json`, with a filing date when available. Add date extraction to its existing graph loader. Use the explicit creation date first, then the existing dated filename. Missing, invalid, or future dates produce an unknown-age finding. Edits and checkout timestamps do not change age.
2. Garden compares the filing date with the scan's UTC date. Include requests aged seven days or more, and report unknown ages separately. Keep open Proposed requests visible while awaiting a reply. Exclude Deferred, Rejected, and Accepted requests. Also exclude requests with a recorded owner disposition when the source update is still pending. Blocked implementation tasks do not change a request's eligibility.
3. After filing or grooming a proposal, Intake queues a decision for Oversee. The brief contains the request ID, owning division, repository, source location, title, age when known, and the options **Accept for build**, **Investigate**, and **Reject-Defer**. Filing and grooming can route a new request immediately. For existing work, begin with a bounded, oldest-first review by division. The full audit remains available as briefs enter the queue in batches.
4. The division lead records the owner's answer on the source request. The lead closes the linked brief through the authorized decision flow. Acceptance changes the request to Accepted. A build still needs normal authorization. Investigate records a read-only next step. Reject-Defer records the specific choice and any revisit condition. An open brief stays answerable. A closed brief preserves the answer. An owner-initiated revisit uses the existing record.

## Units

Ops units use this repo's Sprawl charter.

Pin the `intake-ready` revision and its `ready --json` fixture before starting `ops-garden`. Include one response with a filing date and one without it. Intake owns this prerequisite. Garden treats the filing date as optional and reports unknown age when the field is absent.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| ops-keyed-brief | File one decision per request in the Oversee queue | agent_ops.divisions, agent_ops.list_views | - | yes | `just test plugin/tests/test_divisions.py` |
| ops-garden | Scan eligible repos and publish a grouped backlog finding | agent_ops.garden, tests.garden | ops-keyed-brief | no | `just test plugin/tests/test_garden.py` |
| ops-health | Show the backlog in division health using the garden digest | agent_ops.division_status | ops-garden | no | `just test plugin/tests/test_division_status.py` |

## Intake units

Launch these units from the Intake repo under its Sprawl charter. Compile the Intake run's own units there.

| Unit | Sprawl module | Prerequisites | Check |
| --- | --- | --- | --- |
| intake-ready | intake-cli | None | `just test-intake-cli` |
| intake-route | skills | intake-ready and ops-keyed-brief | `just ci` and queue replay |

### Intake readiness and routing

Keep the current JSON buckets and add an optional filing-date field to request rows. Test dated scaffolds, older filename-only requests, undated requests, and the existing Proposed and Deferred classification.

Use request rows only. A proposal with several tasks still gets one brief. Keep the original graph ID, including its original namespace, across title edits, moves, and worktrees.

In `collect-requirements`, route after the saved record passes validation. In `groom-backlog`, route newly eligible records and the bounded backlog batch. In `run-intake-backlog`, route parked Proposed requests before compilation.

All three use the same instructions, Intake query, and keyed Ops command. Pass record text as argument values. If the CLI or authority is unavailable, report the affected IDs for the lead to retry.

### Agent Ops decision storage

Add an optional keyed filing mode to `agent-ops brief add`. Use `intake-proposed:<original graph request ID>` as the key. Read the entire ID from Intake, including its namespace. If a move requires a new graph ID, the lead must link it to the original key before routing. Test a move between repos and a changed ID linked to the original key. Both must return the existing brief.

Store keyed decisions in the canonical Agent Practice queue. Oversee reads them through `brief list --for-oversee`. Persist an optional source-division field distinct from the queue division. Keep it in the archive and expose it in Oversee and division health. Garden resolves the current owner from the scanned repo.

Allow about four to six lines in `agent_ops.list_views`. Show `source_division` in `brief_list_view.py` at the current rendering around lines 66–69. Update the subject key in `list_format.py` around lines 44–48 so distinct keyed briefs with the same title both appear. Keep title-based deduplication for unkeyed briefs. The existing JSON serialization carries the field. Keep the list regressions in `plugin/tests/test_divisions.py`.

Use the existing division-file lock for lookup and insertion. Under that lock, check live, resolved, and archived rows before adding a key. Preserve the key on resolution and archive. Return the existing brief ID on retry. Wake the receiving desk only on insertion.

A title edit, two simultaneous callers, a crash after the write, or a later archive must all leave one owner question. Retain keyed records in the existing archive. Test a concurrent pair and an archive followed by a retry. Check that an ordinary worker result and an older unkeyed brief still work.

Before backfill, account for existing linked owner decisions and briefs. Verify the source link before associating them with a key. Check the count of open backfill briefs for the source division under the same lock as key lookup and insertion. Test the first batch against the audit counts, a repeat while all five slots are occupied, and a refill after a decision closes.

### Garden and division health

Reuse `garden_report.scan_grouped` from `garden.py` through its existing divisions import. Budget zero lines in `garden_report.py`. Use the existing division repo resolver, explicit repo scope, and sidecar handling. Include all configured division repos in the default backlog pass. This includes a repo with no recent run. Keep the existing scope of the unrelated Sprawl and Docs scans. Check each canonical checkout once and preserve its owning divisions. Include graph-backed issue paths, such as Book Workbench's `docs/issues/`.

Use the installed Intake command and its existing dependencies. When a checkout fails, report its name, owning division and CLI diagnostic in the full digest. Carry the unavailable checkout count into the division preview, even if that division also has readable results. Other checkouts continue. Batch only where errors remain attributable.

Feed the CLI result through garden's per-repo scan and existing per-division digest. Give the summary a stable prefix and count. In full output, list ID, title, age, repository, and division in oldest-first order with a stable ID tie-break. Keep the routine digest bounded and point readers to the full output.

Escape line breaks and Markdown-sensitive data. Reuse the brief history to exclude resolved owner dispositions. Garden reports the backlog without filing decision briefs.

Update `agent-ops divisions --report` to retain the backlog summary in the division preview. Do this when other findings fill its two slots. Read the garden digest and show its freshness. This command keeps its current fast path.

Test missing and stale digest data, an inactive repo, a sidecar with duplicate paths, the six- and seven-day boundary, a response without the optional filing date, and a Deferred request. Parameterize the existing garden fixtures to replay 139 successful checkout responses and the three named failures from the audit. Require all 139 aging rows, all three unavailable checkouts, and incomplete coverage for Series Engine and Local Generation Services. Check that repeated scans create zero briefs.

## Integration order and rollback

The comms and chat plan owns edits to `garden.py`, `garden_scan.py`, and `test_garden.py`. Its escalation also reads general findings. Planning commit `2583e1a` already puts the follow-ups plan in this dispatch base. Its proposed implementation changes the garden, division brief, and test modules again.

Wait for garden-comms-chat run `r-20261214-0554-53ec` and garden-followups to land before starting `ops-garden` or work in `agent_ops.divisions`, `agent_ops.garden`, or `tests.garden`. Complete the corresponding split reviews first. For divisions, also wait for the `test_divisions.py` redesign in brief `b-20261214-0317-b9b1` to land. For list views, wait for the companion `digest-order` and `granted-briefs` changes.

Rebase on the landed work. At unit start, measure the landed size and remaining headroom, then size the unit's patch. If it exceeds the remaining headroom, request only the measured residual with the matching `redesign:<module>` scope before proceeding. Keep backlog rows out of repeated infrastructure escalation and guardrail dispatch.

The Intake data-unit can proceed in its own repo. Verify its installed copy in an isolated prefix. Verify that copy and the keyed Ops command together before enabling the Intake routing instructions or the garden consumer. Run `just ci` in each repo.

Replay one new request from capture to Oversee. Close its decision. Rerun capture and grooming. Check the next garden and division reports.

If rollout fails, revert or disable the consumers first. Keep keyed brief history and owner answers available for retry.

## Grants and decisions

The seven-day UTC threshold, immediate routing for newly filed items and five open backfill decisions per division are proposed defaults. Owner decisions on individual requests remain separate from approval of this plan.

Expert brief `b-20261214-1100-f28b` accepts a 500-line plan budget and zero new modules, import edges, or wire formats. Record the plan budget grant before starting the run.

The baseline comes from `agent-practice-sprawl measure --json` at Ops `18b9fd5` and Intake `2cd74c4`. The estimates include tests in their declared modules. The audit replay extends existing garden fixtures and the list regressions stay in the divisions test file.

| Repo and module | Baseline lines | Baseline cap | Added estimate | Grant at unit start |
| --- | ---: | ---: | ---: | --- |
| Ops `agent_ops.garden` | 523 | 530 | 115 | Measure residual after predecessors and split review. Use `redesign:agent_ops.garden`. |
| Ops `agent_ops.divisions` | 1416 | 1416 | 150 | Measure residual after predecessors and split review. Use `redesign:agent_ops.divisions`. |
| Ops `tests.garden` | 261 | 261 | 80 | Measure residual after predecessors and split review. Use `redesign:tests.garden`. |
| Ops `agent_ops.list_views` | 809 | 915 | 6 | Fits the cap. |
| Ops `agent_ops.division_status` | 778 | 820 | 35 | Fits the cap. |
| Intake `intake-cli` | 3352 | 3450 | 85 | Fits the cap. |
| Intake `skills` | 230 | 244 | 25 | Request a cap of at most 255 in the Intake repo. |

Record and verify each required `limit-weakening` receipt in its owning repo. Use the division lead and independent expert route where verified authority covers the scope. Escalate any scope outside that authority.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | ---: | ---: | ---: | --- |
| New modules or packages | 0 | 0 | 0 | Use existing boundaries. |
| New external services or daemons | 0 | 0 | 0 | Use the existing garden schedule and Oversee queue. |
| New protocols or wire formats | 0 | 0 | 0 | Extend existing JSON output and brief fields. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Use the CLI, subprocess runner and brief store. |
| New lines, estimated | 500 | 496 | 0 | Includes source, tests and skill updates. |

## Library search

Not needed: Intake already parses the graph. Ops already runs subprocesses, resolves divisions and stores briefs under a lock. The change uses existing dependencies and import edges.
