---
kind: plan
status: draft
date: 2026-12-16
last_verified: 2026-12-16
level: I1
---

# Wake gatekeeper and recurring architecture findings

A shared wake gatekeeper should admit actionable work once per semantic episode and send it through one durable outbox per destination. Garden should also detect recurring repair classes and wasted turns across every repository and standing desk.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-16
- **Read when:** designing wake delivery, Garden escalation, or cross-repository recurrence detection.
- **Search terms:** wake storm, semantic intent, outbox, ready worklist, circuit breaker, rule of three, no-op turns.

## Evidence and scope

Audit brief `b-20261217-0159-cb02` traced the live ledgers and source on omarchy-main. It inspected checkout `9f49479` and CLI provider `0fbe218`. The tick timer was set to 30 seconds. A ledger receipt alone does not prove a pane prompt. The audit was read-only. It did not replay live prompts or run CI or installer tests. This design covers Agent Ops wake producers and Garden detectors for practice and non-practice repositories. It does not authorize implementation or deployment.

The audit found these repeat paths:

- Deferred integrations produced 11 and 4 identical wrong-branch briefs for two dispatches. Thirteen were resolved and two remained open. Resolution allowed the same unresolved condition to create another brief and wake. The inbox retained 37 ready-work notices. Snapshots grew from 13 to 14 IDs and included deferred blockers. Passive info, dispositions, gate passes, draft plans, digest changes, subset cycling and worker rest transitions can affect readiness. A hold covers only IDs in its referenced snapshot.
- Oversee retained 159 identical acknowledged decision-review messages. Acknowledgement hides a notice while pending work can be reseeded. A five-item preview can discard a notice despite remaining review work. Receipt keys can change with the previous key and whole review map. The count proves duplicate receipts, not an immediate re-wake after every acknowledgement.
- Garden treated its own escalation handoffs as stalled sources. Five retained escalation handoffs cited earlier escalation IDs. Rendered-text cooldowns and digest keys change with source IDs, counts, previews or day, enabling further wakes.
- Blocked skeletons explicitly re-alert unread receipts each tick. Timer and Stop ticks can run sequentially despite serialization. Consult wakes hash raw backlog or output, so timestamps and status lines change identity without changing work.
- Sleep acknowledgement can request another note while the same pane still waits. Rotation uses a separate request key. The standalone sleep timer was inactive during the audit.
- Ambiguous pointer delivery can roll back or re-arm a watermark after Herdr accepted a prompt. Archive lookup misses some unprioritized or stale open records; explicit messages can bypass watermarks. Aliases and canonical queues can reach one pane through separate locks.
- Handoff insertion and delivery both request a desk start. The awake check prevents proof of two prompts. Ready-work can count the same delivered source again. Decision routing can recreate a suppressed or missing notice. Dialog review and recovery have separate keys, and recovery treats work completion as acknowledgement. Existing route receipts bound those paths.
- Dirty checkout reports replace blockers when text changes. Offload collection relays before recording remote IDs, and expired-remote reporting has a similar window. Dispatch queue flags and terminal merge records can follow brief creation, permitting crash replay; elapsed minutes also change titles. Clean-wait may call a wake hook for a reused brief, usually coalesced by its stable receipt. Unit integration already locks and records blocked units; scheduled executor recovery already reserves bounded attempts with backoff.
- Stale tracked messages retry held delivery before the stale check and may advance from retry to lead blocker to Oversee without a stage-specific wait. Send locks do not resolve ambiguous forced delivery. Standing handoff reminders already use a bounded episode keyed by handoff and last linked run, ending in a blocker; retain that pattern.

## Intent, eligibility and delivery contracts

1. **Stable intent.** Identify an intent by canonical recipient desk, source, condition and material revision. Keep an incident stable across acknowledgement, brief resolution, retries, archive and restart. Reopen only for a verified condition transition, a material revision or an explicit re-alert. Store completion, acknowledgement and notification separately. Presentation and severity do not change wake identity unless they change the recipient's action. Use durable per-decision revision receipts, never rendered previews. Share one sleep-note request per pane generation.
2. **Actionable worklist.** Derive item-level readiness from canonical state, including plans, authorization, runnable IDs and material revisions. Exclude passive information and disposition briefs, generated notices, held or blocked work, completed integrations and duplicates. Keep a monotonic per-desk ledger of notified eligibility episodes. Reordering, removal, timers, worker activity, acknowledgement, digest rewrites and passive additions create no wake. A released hold or newly available execution slot exposes an item once when it can run.
3. **Single outbox and bounded escalation.** Every producer, including timer, Stop and manual paths, reserves intent and attempt atomically in one durable outbox per canonical destination. Batch and serialize sends across aliases and channels. Reconcile ambiguous sends against a delivery receipt before retrying. Retain tombstones through archive. Apply a per-desk cooldown, retry budget, bounded backoff and circuit breaker across channels. Park unresolved items visibly when the breaker opens. Each escalation has a source episode and terminal stage. Generated alerts cannot become Garden escalation sources. Log sends, deduplication and suppression by intent. Preserve pause and cutover fences, while allowing urgent new work priority within explicit limits.
4. **Replay proof.** Replay the observed Omarchy, Oversee and Garden episodes in disposable state. Property-check ten identical ticks and concurrent timer, Stop and manual passes. Exercise acknowledgement, resolution without repair, archive, aliases, reordering, unrelated work, temporary inventory loss and crashes on both sides of send. Assert bounded notices and prompts, and one fresh wake for genuinely new or newly actionable work. Include a prompt accepted with its response lost, more than five review items and Garden seeded with its own output.

The outbox must keep an ambiguous attempt pending until a reliable receipt resolves it. If acceptance cannot be determined, park it visibly rather than guessing and sending again. Producers must record their state transition and intent reservation together, or use an idempotent recovery protocol that closes the crash window. Existing bounded executor and handoff reminder behavior remains in force.

## Cross-repository Garden detectors

Garden evaluates all registered repositories, including non-practice repositories. It reports missing history or telemetry as coverage gaps rather than clean results. It groups fix commits and incidents by repository, module and failure signature using traceable evidence. Three or more distinct fix commits for the same class since its last verified structural refactor emit a **Class-Level Architecture Finding**. This count has no wall-clock window. Deduplicate commits and incidents. Retain the contributing revisions and incident links. Require evidence of a relevant structural refactor to reset the count. A reset requires the refactor commit, evidence of a structural change addressing the failure, and a recorded owning-division review identifying each affected repository, module and failure-signature key. Reset only those keys at that commit and preserve their prior history. Ambiguous signatures or refactor boundaries require review. They must not silently reset or merge unrelated classes. Incidents supply classification and corroboration. Three incidents alone do not meet the three-commit threshold.

A second detector measures no-op or thrash turns across all standing desks and workers. A turn is a recorded agent execution interval. It is a no-op when it makes no material state change and produces no new actionable decision or evidence. It is thrash when repeated turns revisit the same unresolved episode without material progress. Record total eligible turns, each category, exclusions, source coverage and the ratio for a stated reporting window. Do not count a productive investigation as a no-op merely because it changed no files. Treat missing telemetry as unknown. Set alert thresholds from observed baselines before enforcement. Surface the evidence to the owning division for review.

Both detectors emit stable finding identities and material revisions through the same gatekeeper. They never use generated alerts as new incidents. A finding stays visible while unresolved without generating a new wake on every scan.

## Acceptance and rollout

Use disposable ledgers, fake delivery receipts and repository fixtures. Verify that duplicate commits and unrelated fixes do not meet the recurrence threshold. Verify that three matching fixes do meet it, regardless of elapsed time. Verify that a relevant structural refactor resets only its class. Cover non-practice repositories, missing history, missing turn telemetry, productive read-only work and repeated unproductive turns. Verify every producer uses the shared outbox. Verify that no migration drops existing holds, pending decisions or archived tombstones. Roll out behind the existing pause and cutover fences after isolated verification. Live installation remains a separate authorized step.

## Complexity budget

This design does not authorize implementation. Before implementation, inventory the existing state stores and delivery paths and set budgets under the applicable approval rules. Reuse existing scheduling and delivery infrastructure where it meets these contracts.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | unset | unset | unknown | Requires implementation inventory. |
| New external services or daemons | unset | unset | unknown | Requires implementation inventory. |
| New protocols or wire formats | unset | unset | unknown | Requires implementation inventory. |
| New abstraction layers or wrappers around a framework | unset | unset | unknown | Requires implementation inventory. |
| Dependencies | unset | unset | unknown | Requires library comparison. |
| New lines | unset | unset | unknown | Requires implementation design. |

## Library search

not needed: This dispatch produces a design only and selects no library. Before selecting storage or adding a dependency, compare existing repository facilities and suitable maintained libraries against the atomic reservation, recovery and licensing requirements.
