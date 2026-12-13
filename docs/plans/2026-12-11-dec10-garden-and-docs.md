---
kind: plan
status: draft
date: 2026-12-11
last_verified: 2026-12-10
level: I1
---

# Fix December 10 Agent Ops failures and document shipped features

Fix Garden's ledger incident counts, replay the decision and rotation failures, and document Agent Ops behavior that operators can verify today.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-10
- **Read when:** carrying out the December 10 Garden standing order or reconciling its midnight tail.
- **Search terms:** Garden audit, December 10, ledger retries, decision routing, leader rotation, feature documentation.
- **Relates to:** [Agent Ops operator guide](../../plugin/README.md) and [standing divisions ADR](../adr/0004-general-staff-divisions-and-standing-oversee.md).

## Goal

Give the overnight route a verified queue and a fixed starting point for midnight reconciliation. Produce feature docs for behavior that operators can reproduce through an installed entry point.

## Architecture

The Garden scanner owns ledger aggregation. Decision and rotation replays stay with their current test modules. A separate docs unit verifies the shipped CLI, timer and hook behavior. The division route joins unit receipts and the midnight tail before it files the morning brief.

## Tech Stack

Use the existing Python and pytest harnesses, Git worktrees, the disposable Herdr rollout harness and Agent Practice Docs.

## Global Constraints

Use owner-only state for archive evidence. Preserve the current provider order, standing holds and plan approval gates. Compare the checkout with the deployed provider before documenting a live capability. Stop the overnight queue by 07:00 EST or when the authorized work is done.

## What the first cut covered

The standing order covers December 10, 2026, from 00:00 inclusive to December 11 at 00:00 exclusive in America/New_York. The archive cut ends at 22:21:20 EST inclusive. File modification times selected candidate files. Embedded timestamps determined record membership.

| Host | Provider archive coverage at the first cut |
| --- | --- |
| Main | Codex JSONL: 980 files, 747 dated sessions, 10,904 dated records. Claude JSONL: 269 files, 245 dated sessions, 48,241 dated records and 34,919 undated records. No candidate Grok session files changed in the standard store. Antigravity had 223 recently touched native conversation databases. Three consistent snapshots exposed a protobuf-backed step schema outside the collector's supported formats. |
| Legion | One Codex rollout, one dated session and 18 dated records. No dated candidates in the standard Claude, Grok or Antigravity conversation stores. The Claude headless worker has a verified main-side brief receipt. |
| Basement and Asus | Both answered read-only inventory over the existing SSH connections. Standard Codex, Grok and Antigravity conversation roots were absent. No candidate Claude project archives changed. Both have a Claude prompt history file, which lacks assistant outcomes. |

The collector excluded the three named Garden audit sessions and descendants identifiable from archive lineage. It parsed 94,082 normalized records, of which 59,163 were dated in the window. Reconciliation ran in batches. It classified 2,392 request candidates and zero recognized automation attempts. These are machine classifications. Separate operational evidence establishes attempts and outcomes. Cross-batch joins, native Codex SQLite-only records, unindexed provider stores and cloud-only histories remain coverage gaps.

The independent provider audit cut at 22:17:28 EST. It recovered dated user steps in 218 Antigravity conversations. Of 596 prompt-index rows, 175 lacked a conversation ID and 420 matched user-step text. The audit found no dated Grok conversation evidence in the stores it identified. It linked dated briefs to 489 of 496 non-audit dispatches. Codex had 14 candidate response gaps and 202 repeated worker prompts awaiting task matching. Claude had four candidate gaps without later text by the cutoff. Treat these as unresolved observations until a later answer or task receipt can be matched.

Main's operational pass includes 2,094 event rows, 1,779 brief rows, 477 handoff rows and 297 decision rows at 22:21:20 EST. These are source row totals. The earlier operational receipt resolved 37 populated ledgers through Git common directories and found five run records without a ledger. Six scheduled rotation passes finished, with one replacement and five hold entries. The temporary report inventory, decision recovery receipts and prior nightly review informed triage. The December 10 nightly review had yet to run.

The independent live Herdr sample matched 26 of 39 main Codex references and 14 of 14 Claude references to dated transcripts. Four Antigravity panes lacked usable references. A later read-only remote Herdr inventory found one idle Codex agent on Legion and zero agents on Basement and Asus. These snapshots establish live inventory at observation time. Historical rotations come from the journal and correlated receipts.

The operational receipt, rollout verification and source inspection corroborate the findings below. Raw transcripts, receipt payloads and session identifiers stay in owner-only state outside Git.

## Verified failure families and planned checks

| Failure family | Distinct evidence | Lowest check to add |
| --- | --- | --- |
| Rotation loses the requested provider before the checkpoint exists | Five explicit Codex rotations returned early in one coordinated change. Five later provider-local Stop launches used the outgoing providers across the same five desks. Installed revision `574ba4c` also permits fallback on explicit Codex hook failure. The post-cut rotation fix passed checkout CI and covers installed CLI selection and explicit hook failure. | Layer 2 and 3. Replay the remaining early-request case through the normal launcher in disposable Herdr. Keep the existing explicit hook-failure replay. |
| Running Codex threads retain old hook approvals after plugin replacement | Eleven watcher receipts across three generations. A separate sweep found 10 of 25 inspected panes affected and overlapped the watcher. The rollout observed stale hooks in an open thread, then success after same-transcript resume and in a fresh thread. | Layer 3. Extend the existing rollout proof with a changed bundle, an open thread, resume and fresh launch. The separately owned selector work controls production changes. |
| Decision review routes miss a busy child or wake a cleared record | Two blocked review cases across three dialog revisions, plus two obsolete revisions in one wake episode. The installed tick skipped all four obsolete Bede receipts while preserving decision links. | Layer 2. Replay busy child, reachable owner, revised dialog, acknowledgment and cleared replay through the decision tick. |
| Garden misses or inflates run ledger incidents | One run emitted 125 no-progress rows. The earlier pass found 30 blocked rows and 19 merge failures. The scanner reads a literal checkout `.git` path, recognizes `block` while writers emit `blocked`, and uses the event timestamp field even though ledgers write `time`. | Layer 2. Resolve the Git common directory and count dated transitions. Replay legacy spelling and duplicate retries. |

Treat retries as attempts under one underlying task or incident. The 20 spawn failures include 14 pending-claim rows, three Herdr timeouts and three Codex preflights. One repeated attempt can recover without proving another task completed. Keep unknown outcomes visible until a dated destination receipt or verified artifact resolves them.

The typed handoff queue already records delivery and completion separately. The proposed out-of-band transport remains with its existing build order. Its Herdr project hook approval is on hold. Keep live rotation, publication, plugin activation and owner decisions with their existing owners.

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| garden-ledger | Count dated run ledger transitions from linked worktrees | agent_ops.garden, tests.garden, unassigned | - | yes | `just test plugin/tests/test_garden.py` |
| decision-replay | Replay decision routing through revision and acknowledgment | tests.decision-workflow, unassigned | - | yes | `just test plugin/tests/test_decision_queue.py` |
| rotation-replay | Replay deferred explicit-provider rotation and safe hook failure | agent_ops.leader_lifecycle, unassigned | - | yes | `just test plugin/tests/test_rotation_guard.py` |
| hook-replay | Check changed plugin trust across open, resumed and fresh threads | agent_ops.codex_hook_incidents, unassigned | - | yes | `just test plugin/tests/test_codex_hook_incidents.py` |
| feature-docs | Verify and document shipped operator flows | unassigned | - | yes | `just docs` |

## Work and acceptance checks by unit

The current Agent Ops path gate classifies files claimed only by a Sprawl `tests` entry as `unassigned`. It also places feature docs in that scope. Each unit's authority is limited to the paths named below. The integrator should check those paths before merging.

### Garden ledger

Own `plugin/scripts/agent_ops/garden_scan.py` and `plugin/tests/test_garden.py`. Resolve linked worktrees with the existing subprocess runner and Git common directory interface. Preserve the current module import boundaries. Use ledger `time` and honor the window. Accept legacy `block` as the same transition as `blocked`. Include `merge-failed` transitions. Use run, unit and state transition to collapse repeated reports until a later transition starts a new episode. Cover a linked worktree, out-of-window and undated rows, repeated stalls, blocks and merge failures, and a new stall after progress. Keep the separate event-log timestamp contract.

### Decision replay

Own `plugin/tests/test_decision_queue.py`. Use the existing test harness to run the decision tick with a busy child lead and a reachable owning lead. Verify that one decision survives a dialog revision. Verify that one receipt is acknowledged. Verify that later ticks neither re-wake a cleared record nor consume the next question early. Reuse the installed Bede result as evidence for obsolete receipts. File a brief for any production gap that the replay exposes in `agent_ops.decisions`.

### Provider rotation replay

Own `plugin/tests/test_rotation_guard.py`. Inspect the existing provider-switch and rotation follow-ups before editing. Verify that an explicit pane-bound request which precedes the checkpoint gets a visible deferred result. Verify that one eligible replacement consumes the request. Verify that an explicit Codex hook failure holds the request with a receipt. If the existing owner is still changing the launcher, file the red replay and coordinate that branch before changing production code. Keep the real desks and quota settings untouched.

### Codex hook incident replay

Own `plugin/tests/test_codex_hook_incidents.py`. Run its existing replay for repeated screens and new generations. For the runtime comparison, use the existing disposable `just smoke-codex-rollout` recipe. Use locally verified previous and candidate revisions. Record open, same-transcript resume and fresh outcomes and the scan's exclusions. A production selector or trust change belongs to its existing build order.

### Feature docs

Own the feature index and these pages in `docs/features/`. Use the Agent Practice Docs feature template. Link each active page from the index. Record the provider and installed revision for each proof. Run `agent-practice-docs reindex` before `just docs`, which invokes the strict Docs check.

| Page | Feature module | Normal entry point and proof |
| --- | --- | --- |
| `decision-routing.md` | `agent_ops.decisions` | Read `agent-ops decisions list` and replay the scheduled decision tick. Show configured ownership, review recovery, acknowledgment and skipped obsolete Bede decisions. |
| `leader-rotation.md` | `agent_ops.leader_lifecycle`, `agent_ops.quota_select` | Cover the rotation timer, leader Stop and an explicit provider selection. Show checkpoint, hold and verified replacement. Mark deferred-intent behavior pending until a passing replay. |
| `codex-hook-recovery.md` | `agent_ops.codex_trust`, `agent_ops.codex_hook_incidents` | Use the verified rollout and normal managed launch. Explain what changes in open, resumed and fresh sessions, and distinguish project declarations from source-verified local plugin approval. |
| `standing-handoffs.md` | `agent_ops.handoffs` | Use `agent-ops handoff list` and a disposable typed handoff. Show delivery, receiver acknowledgment where applicable, completion and the link from a ticked run to its standing order. |
| `worker-run-reconciliation.md` | `agent_ops.units`, `agent_ops.summary` | Verify status and completion on a disposable landed run. Identify the available installed behavior and record a gap where the current checkout and deployed provider differ. |

## Midnight reconciliation and handoff

1. From the division route, check for an active linked run. In each worker brief, point to the plan in the shared checkout and name the assigned unit section. Apply the Codex-first order and use the normal standing-order command and plan approval gate.

   ```sh
   agent-ops start overnight --tick --handoff h-20261211-0316-df21 --plan docs/plans/2026-12-11-dec10-garden-and-docs.md
   ```

2. After midnight New York time, collect `(22:21:20 EST, 00:00:00 EST)` for the December 10 archive cut. Reconcile the separate operational worker cut at 22:17:34 EST with overlapping stable IDs and timestamps. Review archives written late whose embedded record time still belongs to December 10. Keep later recoveries as follow-up receipts with their own timestamps.
3. Compare recipient acknowledgments and verified artifacts before closing handoffs. Retain first failure and later recovery under the same record. Carry unavailable stores, unresolved outcomes and explicit holds into the digest.
4. Reindex Agent Practice Docs after integrating feature changes. Run the unit checks and `just ci` from the repository root. Run `wait-for-cpu` first when available and parallel builds may be active. Record the exact integrated revision tested, the scoped results and any checks still pending. File the morning brief by 07:00 EST or earlier when the ready work and tail reconciliation are complete.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Use the existing Sprawl ownership map. |
| New external services or daemons | 0 | 0 | 0 | Use existing run and review surfaces. |
| New protocols or wire formats | 0 | 0 | 0 | Keep the current events and ledger formats. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Use the existing scanners and test harnesses. |
| New lines, estimated | 450 | 450 | 0 | Allow 225 lines for code and tests, and 225 for feature docs. Measure each module against its own ceiling before editing. |

## Library search

not needed: reuse Git, the Agent Ops test harnesses and Agent Practice Docs.
