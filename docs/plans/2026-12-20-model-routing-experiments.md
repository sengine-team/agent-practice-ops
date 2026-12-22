---
kind: plan
status: partial
created: 2026-12-20
last_verified: 2026-12-21
---

# Can better plans and checks lower the cost of an accepted feature?

Test cheaper builders on new work that teams already need. Give each task one planner
and one builder. Count every attempt and follow the feature through merge and later
defects before deciding whether routing should change.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** measuring delivery cost, choosing planners and builders, or designing routing experiments.
- **Search terms:** model routing, feature cost, usage_facts, completions, determinism, Oversee, shadow routing, randomized controls.

## Goal

Find out whether investing in planning and deterministic checks reduces **both tokens
and API-equivalent dollars per accepted feature** while preserving quality. Compare
the extra cost of improving a plan with the cost of assigning a stronger builder.
Include the time people spend intervening and the delay before merge.

Owner handoff `h-20261220-1107-bb8d` sets the goal. The later owner handoff `h-20261220-1109-2a16`
limits historical analysis to deterministic, read-only aggregation of existing
records. Leave missing fields unknown. Only independent new tasks enter experiments.
This document authorizes no implementation, dispatch or routing change.

## Global Constraints

- The planner supplies requirements, boundaries, dependencies, decisions, signatures,
  allowed changes, failure cases, acceptance criteria and verification commands.
  Plans contain no implementation or executable tests. The builder owns code and tests.
- Keep ordinary worktree isolation, independent review, acceptance checks, scope,
  holds, permissions and [landing rules](../features/build-review-land-pipeline.md).
  Keep required checks equally strong across groups. Never waive a gate for a trial.
- Assign each task once. Allow only normal verification, necessary clarification,
  bounded retries and ordinary escalation. Never launch competing solutions.
  Historical analysis calls no model and creates no work assignments.
- Respect quota, model availability, explicit overrides and existing authority for
  spend, live installs and releases. Dashboard token access is a separate task.
  Keep authentication and authorization intact. Expose no prompts, credentials or
  transcript paths in reports.

## Architecture

Start with a read-only audit. Use its coverage report to decide which comparisons
the records support. Add prospective measurements alongside normal dispatch only
after that proof. Keep recommendation, assignment and actual execution distinct.

### Audit the two sources before counting cost

1. Freeze both inputs using the procedure below. Use the same half-open UTC
   window and host list for every count. Never refresh the live index or open
   either source for writing.
2. Inspect `usage_facts` in `dashboard_index.py` and `dashboard_index_facts.py`.
   Count token-bearing model allocations once by stable event ID. A turn may split
   across models. Tool, skill and context observations contribute no extra tokens.
   Check for aliases and duplicate imports across hosts before combining sources.
3. Inspect `usage/completions.jsonl` and `token_usage_attribute.py`. A dispatch
   completion uses its dispatch ID as `run_id`. A unit completion uses run and unit
   IDs. Both append cumulative session records without turns. Reconcile session
   keys with bindings and existing session records, then join dispatch metadata,
   verification, review, merge and defect evidence by explicit IDs.
4. Compare totals on identical session spans. Use event counts first. A cumulative
   series of 100, 100, 140 represents 140 tokens from a known zero start. Use only
   the 40-token increment if the window starts after the first 100. Use deltas
   only for proven gaps with known boundaries. Never add snapshots to covered events.
   Quarantine counter resets, conflicting bindings and ambiguous overlaps.
5. Report counts and token shares for matched, duplicated, missing, conflicting and
   unassigned records by harness and role. Include attempts with no completion.
   Keep unattributed work visible. A time match, a model name or a completion alone
   cannot establish ownership or acceptance.

The handoff's seven-day estimates are validation targets only. It counted 901 build
completions and put orchestration at 24.2% of tokens, including 2.7% of all tokens
for Oversee. It estimated about USD 7,231 in API equivalents, including about USD
1,426 for orchestration and USD 151 for Oversee, excluding premiums.

A local read on December 20 used December 13 at 11:07 UTC through December 20 at
11:07 UTC, excluding the endpoint. It found 903 distinct build dispatch IDs.
Of 21,623,900,827 indexed input and output tokens, orchestration accounted for
5,216,003,931 (24.1%). Its Oversee division accounted for 587,902,237 (2.7% of all
tokens). Another 284 unit completions with blank mode had 273 distinct session
keys. Repeated keys need reconciliation before adding costs.

The independent review in brief `b-20261220-1126-0a4b` found the same 903 distinct
build dispatches but counted 21,606,556,935 tokens in the live index. Neither
reading fixes a repeatable total. The original cutoff, coverage and price version
remain unconfirmed. Recompute the estimates from one capture, explain differences
where possible and show the unpriced share. Unmatched historical tasks cannot
establish which model or plan caused an outcome.

### Freeze and reopen the baseline

1. Ops creates a private capture directory outside the repository. Record its ID,
   hosts, capture times, schema, reader revision, role mapping, rate schedule and
   UTC window in a manifest. For the seven-day check use Unix seconds from
   1797160020 inclusive to 1797764820 exclusive.
2. Open `dashboard.sqlite3` read-only. Pin a read transaction with a first read.
   Use SQLite's online backup from that connection into a new local database so
   committed changes in the write-ahead log travel with the snapshot. Verify
   integrity and close the copy. Never copy the live database file alone.
3. Open `usage/completions.jsonl` read-only. Record file identity and size at open.
   Copy only the prefix through the last newline within that size. Record the
   byte boundary, line count and omitted trailing bytes. Verify the same prefix
   still exists and matches. Ignore later appends. Restart the capture on rotation,
   truncation or a changed prefix. Flag malformed complete lines as unknown.
4. Record each source's cutoff separately. The two reads can see different states.
   Freeze any binding, outcome and price inputs used for joins too. Mark gaps
   between sources unknown. Record byte sizes and SHA-256 digests for all copies,
   then seal them read-only. Run the raw checks below on the copies. Save the
   results, reconciliation and manifest digest in the audit receipt.
5. In a fresh process, verify the manifest and every copy against the receipt.
   Reject missing or altered inputs. Open only the frozen database read-only
   and the saved JSONL prefix. Use the recorded versions and window. Never fill a
   gap from live state. Repeat in a second process and compare sorted results.
   Any difference in counts, amounts, coverage or exclusions fails the audit.

For the raw check, filter `usage_facts` on `occurred_at` and non-null `calls`.
Count rows and sum input plus output overall, for orchestration and for its
Oversee division. Filter completions on `updated_at`. For each completion kind
and mode report rows, distinct run IDs and distinct session keys. Report missing
IDs separately. Preserve both the raw totals and the reconciliation by reason.

### Record assignments and outcomes once

Use an append-only experiment ledger keyed by feature and assignment. Keep it
separate from the rebuildable dashboard index. Link these records with stable IDs.

| Record | Required evidence for new work |
| --- | --- |
| Feature | Project, division, original request reference, intake time, eligibility, initial scores and reasons, acceptance contract version, dependencies and follow-up deadline |
| Assignment | Experiment and policy versions, group, eligible choices, comparison, draw, enrollment probability, conditional arm and model probabilities, joint probability, assigned planner, plan depth, builder tier, control status and override reason |
| Plan and unit | Feature ID, plan ID and revision, unit ID, scope, dependencies, scores before assignment, check inventory, expected commands and result |
| Attempt | Parent attempt, assignment, plan revision, unit if applicable, role, run, dispatch, session, event range, requested and observed model, effort, harness, start, end, result and failure cause |
| Request | Attempt and request IDs, provider timestamp, exact model, raw counters and disjoint token buckets, context measure, write duration, rate version, applied rule and premium or reason unknown |
| Outcome | Independent checks and review, commit, merge time, rejection or abandonment, owner interventions and time, later defect ID, severity, attribution, repair attempts and resolution |

Record planner work before units exist at feature level. Link shared review and
integration once. Preserve the first assignment across retries, revised plans,
fallbacks and recovery. Record corrections as linked entries. Enforce one initial
assignment per task with an atomic claim. A duplicate request returns that same
assignment. A crash after dispatch requires reconciling the existing dispatch
before any further action.

### Proposed interfaces and ownership

These signatures describe future contracts. Readers return data, the allocator
records one decision, and only the existing dispatcher can start a worker.

| Signature | Contract |
| --- | --- |
| `audit(window, checkpoints, sources) → coverage, observations` | Read recorded facts and bindings only. Return unknowns and conflicts with reasons. |
| `score(scope, requirements, checks, rubric) → C, D, evidence` | Record a prospective assessment at intake or unit planning. Preserve the original score. |
| `recommend(scores, eligible_models, policy) → choice, reason` | Return a model, refine, or abstain. No side effects. |
| `assign(task_id, group, choices, draw, policy) → assignment` | Claim the full route once. Later eligibility checks attach to that claim without another draw. |
| `record(assignment_id, event_id, evidence) → receipt` | Accept identical repeats once. Flag conflicting payloads and suspend experimental routing for that task. |
| `price(observation, rate_version) → components, coverage` | Return measured buckets, estimated USD and reasons for missing prices. |
| `report(cohort, cutoff, filters, rate_version) → comparisons` | Reconcile feature totals, denominators, intervals and gaps. Never launch work. |

## Tech Stack

Use the existing Python 3.13 CLI, SQLite, JSONL, quota selection and dashboard.
Start with local aggregation and the standard library. No new service or dependency
is needed for the proof. Builders must check module charters and budgets before
adding storage or dispatch interfaces. This plan changes no code or tests.

Reuse the token conventions in `usage_breakdown_values.py` and role mapping in
`usage_breakdowns.py`. The dashboard's current `RateBook` covers input, cached
input and output. Extend pricing separately before relying on it for promotion.
Use available scope and acceptance evidence. The [plan versus diff design](2026-12-19-plan-vs-diff-integration.md)
and [plan verification design](2026-12-20-plan-verification.md) describe possible
future sources. Missing receipts stay unknown.

## Score the feature and each unit before assignment

At intake, the lead scores the feature before choosing a planner. The planner
scores each unit before builder assignment. Record the evidence and the weakest
unchecked requirement. Use the highest complexity the scope needs and the lowest
determinism its critical requirements support. Missing evidence means abstain.
Record changes after clarification separately so later success cannot change the
starting group.

Before assignment, the score rubric classifies complexity as C0 through C4 and
determinism as D0 through D4.

| Level | Complexity (C) | Determinism (D) |
| --- | --- | --- |
| 0 | C0 mechanical change | D0 open outcome |
| 1 | C1 local change following an existing pattern | D1 discretionary judgment dominates |
| 2 | C2 interacting files | D2 partial checks leave material gaps |
| 3 | C3 cross-module behavior or state transitions | D3 bounded contracts and comprehensive checks |
| 4 | C4 novel design or reasoning | D4 every acceptance condition is mechanically verifiable |

For example, a change to a state transition across modules is C3. Partial checks
make it D2 even if the code is short. A bounded contract with comprehensive checks
could raise a later assessment to D3. Preserve both observations.

### Model choices to test

Use Opus for routine planning, Neon for substantial work and Neon or Astra for
difficult work. Test Neon above Opus. Treat GPT-6.3 Astra and Fable as equals for
exceptional reasoning. These are starting preferences, subject to eligibility.

Compare builder tiers Luna/Haiku, Terra/Helium, Sol/Sonnet, Opus/Neon and
Astra/Fable. Include Grok 4.7 as a separate comparison on eligible new tasks.
Exclude Carbon and Hydrogen from assignments. Use Helium and keep historical
Hydrogen observations separate. Record exact provider model IDs and effort, even
when reporting by tier.

The cells below are hypotheses. “Refine” returns an unclear requirement to the
assigned planner before building. Every cell still requires a safe, actionable
contract. A stronger model cannot decide a reserved owner question.

| Complexity | D0–1 | D2 | D3 | D4 |
| --- | --- | --- | --- | --- |
| C0 | Refine | Terra | Luna | Luna |
| C1 | Refine | Sol | Terra | Haiku |
| C2 | Refine | Sonnet | Terra | Helium |
| C3 | Neon | Opus | Sol | Terra |
| C4 | Astra or Fable | Astra or Fable | Neon | Sol |

## Compare independent new work fairly

1. Register the eligible population, primary comparison, budget, observation window,
   stopping rules and minimum sample before assignment. Start with a few genuinely
   needed, low-risk, independent features within spare quota. Prefer single-unit
   features first. Keep urgent, pinned, dependent or high-consequence work on its
   normal route. Record exclusions and reasons.
2. Group arrivals by project, task family, intake C and D, risk, available
   harnesses and time period. Before intake, register **one comparison per
   group and period**. Require every route in that comparison to be safe and
   available at intake. Otherwise keep normal routing and record the exclusion.
3. Claim each feature once at intake, before a worker sees it. Keep dependent
   units on that claim. Record the eligibility decision, policy, comparison,
   draw and full probability distribution. Repeated requests reuse the claim,
   including a decision to stay outside the trial.
4. Reserve one builder tier at intake and assign one planner. After the planner
   scores all units, confirm eligibility and bind one builder for the task.
   If unsafe, follow normal routing and record the deviation on the same claim.
   Never redraw. Keep all outcomes in the original group, including rescues.

### Allocate the proposed 10% pilot with one draw

Before intake, Ops records the versioned random generator, seed format and
digest of a private random seed for the period. Keep the seed for independent
audit under existing access controls. Seed a separate generator for each
feature with the period seed and stable feature ID in the registered format.
Draw one uniform integer from 0 through 99. Store the generator version,
seed reference, feature ID and slot with the claim. An auditor must reproduce
the slot from those inputs without touching dispatch.

Slots 0–89 stay on the normal route outside the trial. Slots 90–99 enroll. Slots 90–91
follow the current route as randomized controls in every comparison. Use only
the registered row below for the remaining slots.

| Comparison | Slots 92–99 | Probability per experimental arm given enrollment | Probability per eligible feature |
| --- | --- | --- | --- |
| Plan depth × builder strength | 92–93 ordinary/economy, 94–95 ordinary/strong, 96–97 detailed/economy, 98–99 detailed/strong | 20% | 2% |
| Refinement | 92–95 one refinement then economy, 96–99 immediate strong build | 40% | 4% |
| One optional check | 92–95 usual checks, 96–99 usual checks plus the improvement | 40% | 4% |
| Builder comparison | 92–95 registered reference builder, 96–99 Grok 4.7 | 40% | 4% |

Record 10% enrollment and 20% conditional control probability, giving 2% overall
for control. Multiply enrollment by conditional arm probability for each joint
probability. Record any within-arm model mix separately. For example, split
each two-slot factorial arm evenly between two eligible planners using the
lower and upper slot. Each planner then has 50% conditional probability and
1% joint probability per arm. With one fixed planner, record 100% conditional
probability. Record current-route choices as observed, with unknown selection
probabilities where necessary. Only enrolled controls count toward promotion.

Ordinary plans meet the full minimum. Detailed plans add edge cases, typed
boundaries, invariants and a requirement-to-check map. Balance planners across
depth and builder strength. Hold effort and harness fixed where possible.
Report inseparable effects together.

Use refinement only on clear but weakly checked work. Resolve mandatory questions
first and charge the assigned planner's refinement. For optional improvements,
vary one at a time. Track types, property tests, module boundaries, verification
recipes and plan/diff checks separately. Record availability before assignment,
use, cost, failures caught and escapes. Keep acceptance, required checks and
review fixed. Treat existing differences as associations.

Compare assigned groups within the same comparison and period. Estimate savings
from deeper planning at each builder level and the difference between levels.
Compare planners at the same depth and builder level. Use later unit scores and
observed models only for diagnosis. Sparse groups remain inconclusive.

### Handle failures without creating extra assignments

Classify the first failure and contributing causes from normal gate evidence.
Distinguish ambiguous requirements, plan omissions, builder mistakes, missed
checks, flaky infrastructure, quota exhaustion, unavailable models, review
findings and scope breaches. Keep uncertain causes unknown.

- Return ambiguity to the same planner. Pause if a decision needs higher authority.
- Allow at most one normal corrective retry per unit in the pilot, subject to
  stricter existing limits. On repetition or budget exhaustion, stop and escalate
  to the lead. A necessary rescue stays on the same assignment with its full cost.
- Stop on scope breaches or safety violations. Preserve the commit or diff reference,
  check output, decisions and timestamps under existing access controls. Require
  the usual independent clearance before continuing.
- If assignment state is uncertain, hold dispatch until reconciled. If telemetry
  fails, suspend new enrollment, keep the original cohort and label its gaps.

## Count all work through follow-up

For each assigned group, divide the cost of **all attempts on all assigned
features** by the number of distinct accepted features. Calculate this separately
for tokens and API-equivalent USD. Include failed and abandoned tasks in the
numerator. With no acceptances, report available totals
and mark the ratio undefined. An unknown acceptance count makes the ratio unknown.

### Require complete costs for each primary ratio

Reconcile the claim and dispatch records with the full list of attempts, including
those without completions. Report expected attempts, fully measured attempts and
the gap by reason for each group. Count an attempt as complete for tokens only
when all its nonoverlapping counters are known. For dollars also require every
billable component, context rule and rate. Report priced token share only when
the token total is known. An uncertain attempt inventory means unknown coverage.

Require 100% coverage of the relevant numerator and a known positive acceptance
count. Otherwise, with at least one acceptance, label the primary ratio **unknown**
for that measure. Show the known subtotal divided by all accepted features only
as a **partial ratio**. Never use it to estimate savings or construct intervals.
An unpriced call can leave the token ratio valid while the dollar ratio is unknown.

Compare a measure only when both arms meet that rule and the control cost is
positive. Block promotion unless both measures qualify. Treat unresolved attribution
as a gap. Keep genuinely shared overhead separate and apply the sensitivity check
below. Never discard incomplete features to reach the threshold.

### Follow each feature through merge and repair

Count a feature once when all required units pass independent acceptance and review
and the feature merges. Measure intake to merge, including queue time. Report open,
rejected and abandoned counts and ages alongside median merge time and p95, the 95th
percentile of merge time. Use the same fixed intake horizon and post-merge defect window for
each group. Show pending follow-up and block promotion until outcomes mature.
Attribute later repairs to the original feature once and flag late discoveries for recalibration.

Charge planning, clarification, builds, failures, retries, oversight, independent
review, integration, recovery and rework. Count human interventions and minutes
separately. Split orchestration into Oversee and other orchestration by recorded
role and division. Show reviews and Garden separately. Never add Oversee twice.
Report shared overhead without a reliable feature link in a separate pool. Show
sensitivity to allocating it by eligible feature count within division and period.
If plausible allocations reverse the result, hold promotion.

### Keep token measures, quota and prices distinct

- Preserve raw provider counters. Normalize total input into disjoint fresh input,
  cache reads and cache writes according to the provider's recorded semantics.
  Keep output and reasoning separately visible. Count reasoning once when included
  in output. Report total input plus nonoverlapping output and the fresh share.
  Flag impossible splits and missing counters.
- Show measured quota deltas with provider, account scope, window and resets.
  Concurrent usage without a reliable split stays shared. Never infer quota from
  tokens or equate API equivalents with subscription bills.
- Version official API rates by provider, exact model, effective dates, currency,
  source URL and retrieval date. Price each request's disjoint buckets per million
  tokens, including applicable write durations, reasoning rules and long-context
  thresholds and premiums. Apply each provider's threshold to the documented
  request measure. A logical-turn peak cannot price individual calls.
- Keep integer precision through aggregation and round only for display. Reprice
  both groups with a common documented schedule and retain the original version.
  Show a separate comparison excluding premiums for the handoff check. Missing
  rates, splits or context leave the affected charge unknown. Show known subtotals
  and coverage. Never substitute zero or silently drop an unpriced model.

## Show what changed and how certain it is

Filter every view by date, project, division, role, harness, model, C and D.
Label historical, shadow and randomized observations separately. Show the price
version, feature and attempt counts, missingness, follow-up maturity and uncertainty.
Role filters show contributions with the original feature denominator visible.

| View | Decision it supports |
| --- | --- |
| Delivery efficiency | Compare tokens and USD per acceptance, acceptance rate, time to merge, defects by severity, rework and interventions. |
| Planner × builder | Compare plan depth, planner and builder combinations, refinement cost, retries and rescue rates within comparable groups. |
| Calibration | Compare expected and observed success and cost by score, recommendation, actual choice and override reason. |
| Determinism | Show which checks caught failures, what escaped, check cost and how scores changed after planning. |
| Oversight | Split Oversee, other orchestration, review, Garden and unassigned work. Show token, dollar, quota and human time shares where measured. |

Use the original feature as the sampling unit. Standardize arms to the same
intake mix using inverse joint assignment probabilities. Weight costs and
acceptances separately before dividing. Use only groups with support for both
routes. Estimate 95% intervals for cost ratios and safeguard differences by
resampling whole features within randomization groups. Report sparse or undefined intervals as inconclusive.
Choose sample size from observed variability and agreed quality margins before
the controlled rollout. Avoid promotion based on repeated early looks.

## Roll out only after evidence and a rollback drill

1. Prove the accounting on existing records and synthetic counters. Reconcile
   source totals, coverage and exclusions. Verify that analysis creates no dispatch
   and leaves the inputs unchanged.
2. Run shadow recommendations on incoming tasks. Log recommendations and reasons
   alongside actual choices. Keep routing unchanged. Check eligibility, scoring
   consistency and predicted cost against observed outcomes.
3. Test disabling the policy in isolation. Then propose the single-draw pilot
   above with a small quota cap. Stage comparisons in separate periods as enough
   tasks arrive. Do not fill thin groups artificially.
4. Promote only supported groups. Propose requiring at least 20% savings in both
   measures, with each upper 95% cost-ratio bound at or below 0.80 against control.
   Require acceptance, escaped defects, p95 latency and owner interventions to
   stay within predeclared margins, with intervals inside those limits. Any serious
   safety regression, unresolved cost gap or immature sample blocks promotion.
5. Retain randomized controls after expansion. Recalibrate by score and task family
   on a fixed schedule and when models, prices or checks change. Version each policy.
   On regression, quota pressure or unreliable measurements, disable new experimental
   assignments and restore prior routing. Preserve evidence and existing claims.
   Let safe in-flight work finish under normal supervision. Stop unsafe work.

## Acceptance and verification commands

The Practice lead coordinates the following handoffs in order. Each owner gives
the next owner the input IDs, command used, expected and actual results, and a
pass or failure reason. Stop at the first mismatch. Builders supply the executable
checks with their units. Use isolated records and simulated dispatch for the
checks below. Never send historical tasks to a model.

### 1. Ops freezes the audit and pricing baseline

- **Input.** Give `audit` the sealed capture twice in separate processes. Supply
  a second copy with one changed byte. Give `price` a fixed rate book and
  request counts one token below, at and above each documented threshold.
- **Expect.** Both clean runs match the raw counts and reconciliation in the
  receipt. Reject the altered copy before counting. Match each bucket's count
  times its applicable rate per million, including the threshold's equality rule.
  Recompute each charge from the saved request and rate version alone.
  A duplicate event adds zero. Two distinct model allocations of 60 and 40
  contribute 100. The cumulative series above yields 140 or 40 for its two windows.
- **Fail** on any source write, live lookup after capture, model call, dispatch,
  unexplained difference or double count. A reset without boundaries, missing
  cache split or unknown rate must flag the affected measure as unknown.

### 2. Ops and Builds reconcile attribution and reports

- **Input.** Builds supplies acceptance, merge and defect receipts. Ops gives
  `record` and `report` one accepted feature with 50 build tokens, 10 retry,
  10 shared review across its units and 10 later repair. Add 20 tokens on an
  abandoned feature using a different model. Price both models at USD 1
  per million. Repeat the review receipt.
- **Expect.** Count one acceptance, 100 tokens and USD 0.000100 per acceptance.
  Removing the abandoned feature's rate leaves 100 tokens and an unknown USD
  ratio with a partial USD 0.000080. Removing its counters as well leaves only
  a partial 80 tokens and both ratios unknown. Neither case permits promotion.
  With zero acceptances both ratios are undefined.
- **Fail** if any receipt counts twice, a conflicting repeat passes silently,
  a failure disappears, a partial result enters a comparison, or the report
  assigns an unlinked cost to a feature.

### 3. Builds validates scoring before Ops enables shadow reporting

- **Input.** Builds supplies evidence for each C and D combination and one
  incomplete assessment. The quota-selection maintainer supplies eligible,
  unavailable, pinned and excluded model lists. Ops compares `score` and
  `recommend` with the matrix and the normal dispatch record.
- **Expect.** Match all 25 score pairs to their cells. Return refine where
  specified and abstain for missing evidence or no eligible choice. Preserve
  explicit overrides. Record recommendations separately from actual choices.
- **Fail** on a forbidden recommendation, changed dispatch arguments, extra
  worker or overwritten intake score. Hand the shadow comparison to the
  quota-selection maintainer before registering a pilot.

### 4. Ops verifies assignment with the quota-selection maintainer

- **Input.** The maintainer fixes model, effort and quota eligibility. Ops gives
  `assign` 100 distinct synthetic feature IDs per registered comparison, one
  per injected slot. Separately, use a fixed audit seed and distinct IDs to
  verify the generator against independently calculated slots. Race two claims
  for one ID and restart after simulated dispatch.
  Then exhaust quota, force a scope breach and repeat a failed retry.
- **Expect.** Each set of 100 injected slots yields 90 outside, two controls and either four arms
  of two or two arms of four. Match every saved probability to the allocation
  table. Require exact agreement on generated slots. Return the original claim
  on a repeated request or restart and reconcile dispatch.
  Suspend enrollment on quota exhaustion. Hold unsafe work and escalate repeated
  failure without replacing the assignment.
- **Fail** on any duplicate launch, changed group, missing probability, extra
  retry, ignored hold or experiment outside quota. Keep live enrollment off.

### 5. Ops demonstrates the dashboard and rollback to the Practice lead

- **Input.** Load the reconciled report plus a separate 30-token orchestration
  pool with 10 for Oversee. Request each view with and without authorization.
  Exercise every filter against the ledger. Disable the isolated pilot during
  a safe task and submit a fresh eligible ID.
- **Expect.** Authorized totals, denominators, coverage and maturity agree with
  the filtered report. Show 10 Oversee and 20 other orchestration. Deny access
  without authorization. Keep the active claim and route the next ID normally.
- **Fail** on any data leak, missing gap, total mismatch, lost or duplicated
  task or new experimental route. The Practice lead reviews all five receipts
  and the remaining decisions before requesting a live trial.

### Check existing repository behavior

Run these commands from the repository root. Require a zero exit status for
each command. They cover today's behavior. The five contracts above govern
future delivery.

```sh
wait-for-cpu
just test plugin/tests/test_token_usage.py plugin/tests/test_usage_breakdowns.py \
  plugin/tests/test_dashboard_index.py plugin/tests/test_quota_select.py \
  plugin/tests/test_pipeline.py plugin/tests/test_dashboard_http.py
agent-practice-docs reindex
agent-practice-docs check --strict
wait-for-cpu
just ci
```

## Decisions before a live trial

The lead must define eligible projects, exact planner and builder choices, effort,
quota and retry budgets, the initial sample cap and which comparison runs first.
Agree on attribution rules, official price sources, follow-up length, sample
size, quality and latency margins, intervention limits and review cadence before
enrollment. Confirm the proposed 10% share and savings rule against that evidence.
Obtain any required spend, install or release authorization separately.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | This dispatch delivers only the design. |
| New external services or daemons | 0 | 0 | 0 | The audit reads existing local records. |
| New protocols or wire formats | 0 | 0 | 0 | The proposed ledger remains a design. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | The signatures describe future contracts only. |
| New lines, estimated | 0 | 0 | 0 | This plan adds no source or test lines. |

## Library search

Not needed: SQLite and the Python standard library can read the existing Agent Ops records.
