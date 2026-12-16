---
kind: plan
status: active
date: 2026-12-13
last_verified: 2026-12-16
---
# Redesign conditions for agent_ops.dispatch, agent_ops.message, agent_ops.cli and agent_ops.handoffs

The agent-practice overseer approved the Sprawl redesign check for four modules on 2026-12-13, each with conditions that fall due on 2027-01-13. The dispatch, message and cli grants are lead decision b-20261214-0009-87a9, on expert opinion b-20261214-0008-d5ef. The handoffs grant is lead decision b-20261214-0030-ee69, on expert opinion b-20261214-0029-731c. All four are under delegation b-20261213-1704-8cf7. Each is recorded as a `redesign` row in `~/.local/state/agent-ops/sprawl-approvals.json`.

## Why Sprawl asks for a redesign

Sprawl reports `redesign-due` when a module's `budget_lines` is raised twice within 30 days. After merging the division pause, the route-handoff fix and the chat and desk work, four modules reached that point:

- `agent_ops.dispatch` rose from 659 to 664 lines, measured, for the division pause.
- `agent_ops.message` was raised on 2026-12-12 and again on 2026-12-13.
- `agent_ops.cli` rose for chat, desks and the division pause, each by a measured lead grant.
- `agent_ops.handoffs` was raised on 2026-12-09 and again on 2026-12-13, from 770 to 771 lines, measured. Its budget grant to 773 is b-20261214-0015-b7a6.

## Overseer approvals

The pre-build design gate redesigns are recorded in decision `b-20261216-2314-5664` with expert review `b-20261216-2316-3d66`. The charter lists all three checkpoints.

Overseer approved redesign of agent_ops.chat: agent-practice: 2026-12-16: "For the 529-line cap, split chat command routing and formatting from dispatch validation by 2027-01-15. Work toward the previous 520-line cap and preserve live-tab reuse and validation before handoff archival."

Overseer approved redesign of agent_ops.dispatch: agent-practice: 2026-12-16: "Approve the 976-line cap for the pre-build design gate under the existing redesign condition. By 2027-01-13, review overlap and stale checks and consider separating design validation from overlap while keeping the shared pre-launch check."

Overseer approved redesign of agent_ops.offload: agent-practice: 2026-12-16: "For the 1465-line cap, carry forward the named-host resolution review and the 1425-line target by 2027-01-13, or report the measured shortfall. Preserve the checked base through remote launch and local fallback."

Overseer approved redesign of agent_ops.dispatch: agent-practice: 2026-12-13: "No further dispatch raise before 2027-01-13; move release grant validation (dispatch_release.py) into agent_ops.release by 2027-01-13."

Overseer approved redesign of agent_ops.dispatch: agent-practice: 2026-12-14: "Lead decision b-20261214-1907-51c7 grants 857 measured lines for dispatch_overlap.py and dispatch_stale.py from commit 2fac138, based on expert brief b-20261214-1907-8e12 and delegation b-20261214-0919-81d3. Review splitting overlap and stale checks by 2027-01-13."

Overseer approved redesign of agent_ops.message: agent-practice: 2026-12-13: "No further message raise before 2027-01-13; split plan for receipts and stale escalation by 2027-01-13; a new module goes to the owner."

Overseer approved redesign of agent_ops.message: agent-practice: 2026-12-14: "Caps = measured need"

Overseer approved redesign of agent_ops.message: agent-practice: 2026-12-15: "scoped redesign approval for agent_ops.message to cover the worker wake delivery and receipt changes"

The grant is recorded against decision brief `b-20261215-1914-c3e3` and expert review `b-20261215-1916-7c0f`. The 1,570-line cap comes from lead grant `b-20261215-1848-05d9` and expert review `b-20261215-1848-4716`.

Overseer approved redesign of tests.message-receipts: agent-practice: 2026-12-14: "keep the regression tests inside plugin/tests/test_message_receipts.py"

Lead grant `b-20261214-0704-b6ae` and expert review `b-20261214-0704-9429` cover both limits. The closed-worker fix uses 1512 production lines and 398 test lines. The receipts split plan due 2027-01-13 covers terminal receipts, stale escalation, and the placement of their regression tests.

Overseer approved redesign of agent_ops.cli: agent-practice: 2026-12-13: "Only measured lead grants until the 2027-01-13 redesign."

Overseer approved redesign of agent_ops.cli: agent-practice: 2026-12-14: "cli redesign condition allows measured lead grants to 2027-01-13."

Overseer approved redesign of agent_ops.cli: agent-practice: 2026-12-15: "Record the dated Step 2 approval for the measured 1610 cap. Carry the refreshed dispatch cap under the existing redesign checkpoint."

Overseer approved redesign of agent_ops.cli: agent-practice: 2026-12-16: "Lead decision b-20261216-0647-dc4a and expert brief b-20261216-0647-02f1 cover the measured increase from 1610 to 1616 lines for maintenance CLI registration and dispatch in 7da26e9. The redesign checkpoint remains 2027-01-13."

Lead decision `b-20261215-2353-5e1f` and expert brief `b-20261215-2354-960a` cover priority preemption Step 2 at `eddb744`. The `agent_ops.dispatch` cap rises to 869 under the January 13, 2027 redesign checkpoint.

Lead brief `b-20261214-0454-ba38` applies that cli condition to the settle_layout raise on December 14 UTC.

Overseer approved redesign of agent_ops.handoffs: agent-practice: 2026-12-13: "By 2027-01-13, move delivery notice formatting and dependency-brief lookup from handoffs_deliver.py into handoffs_orders.py. Move standing-order list formatting into the existing agent_ops.list_views module, which measures 802 of 915 lines. Bring handoffs to 770 nonblank lines or fewer and verify paused divisions, standing-order reminders, and acknowledgment of completed routes by ID. Keep the existing module boundaries and route any proposed new module or expanded capability to the owner. Allow no further handoffs budget raise before the redesign lands."

Overseer approved redesign of agent_ops.handoffs: agent-practice: 2026-12-14: "Lead decision b-20261214-0818-6e10 grants 774 measured lines for dependency closure and timing checks. The existing handoffs redesign is due 2027-01-13. Keep the 770-line target and verify follow-up delivery alongside the existing cases."

Overseer approved redesign of agent_ops.wake: agent-practice: 2026-12-14: "Lead decision b-20261214-0825-54b8 grants 562 measured lines for the trimmed follow-up regressions, based on expert brief b-20261214-0825-0faf. The wake redesign is due 2027-01-13. Preserve the follow-up regression coverage."

Overseer approved redesign of agent_ops.dispatch_worktree: agent-practice: 2026-12-13: "By 2027-01-13, move folder_trust_toml.py from agent_ops.dispatch_worktree into the existing agent_ops.codex_trust module, keeping the Claude/Codex dispatch entry point and its atomic write path in place; return the dispatch_worktree cap to 760; consolidate fork and checkout regression setup in test_dispatch_worktree.py, preserve the cases, and tighten the test cap to the measured result. No further dispatch_worktree raise before the redesign lands."

Overseer approved redesign of agent_ops.dispatch_worktree: agent-practice: 2026-12-16: "Lead decision b-20261216-1016-d135 and expert brief b-20261216-1017-354a cover the measured 927-line cap for Loop Engineering P1-P2 (commit 74666dd, h-20261216-0252-dc05) so open protected-config holds track the tip before a gate or SHA refusal. The 2027-01-13 redesign checkpoint remains in force."

Overseer approved redesign of tests.dispatch_worktree: agent-practice: 2026-12-16: "Lead decision b-20261216-1016-d135 and expert brief b-20261216-1017-354a cover the measured 768-line cap for Loop Engineering P1-P2 (commit 74666dd, h-20261216-0252-dc05) covering gate-SHA binding and protected-config hold regressions. Fold into the 2027-01-13 fixture consolidation."

Overseer approved redesign of tests.integrate: agent-practice: 2026-12-16: "Lead decision b-20261216-1016-d135 and expert brief b-20261216-1017-354a cover the measured 1161-line cap for Loop Engineering P1-P2 (commit 74666dd, h-20261216-0252-dc05) so the hook-failure fixture names the branch tip. The 2027-01-13 redesign checkpoint remains in force."

Overseer approved redesign of agent_ops.decisions: agent-practice: 2026-12-14: "By 2027-01-13, move Herdr dialog revision and workspace verification into agent_ops.decision_observation and authority output formatting into agent_ops.list_views. Consolidate repeated decision row and source lookups and restore the decisions cap to 970 nonblank lines or fewer. Verify stale-dialog and inventory refusals, caller authority, local dispositions, and owner answer receipts. Keep every receiving module within its existing cap. Use existing modules and allow no further decisions budget raise before the redesign lands."

The decisions redesign grant is recorded in lead brief `b-20261214-0136-0e06` and draws on expert brief `b-20261214-0136-6a3f`.

Overseer approved redesign of tests.offload-return: agent-practice: 2026-12-13: "By 2027-01-13, bring tests.offload-return back to 470 nonblank lines or fewer. Build the dispatch record, remember call and _git_via setup inside _remote_branch, so the real-Git recovery tests share one setup. Move the two main-only routing tests to tests.offload-keep-local only if that suite stays within its 270 cap. Keep every case: the five manual-return cases, the three tip-in-head bases and both fetch failures. Tighten the cap to the measured result. Allow no further offload-return raise before then, and send any new test module or shared conftest fixture to the owner."

Lead brief `b-20261214-0325-8977` records the grant and cites expert brief `b-20261214-0324-676e`.

Overseer approved redesign of agent_ops.divisions: agent-practice: 2026-12-13: "Only measured lead grants until the 2027-01-13 redesign."

The divisions redesign grant is recorded in lead brief `b-20261214-0317-b9b1`. It draws on expert brief `b-20261214-0317-6cdf` for request `b-20261214-0313-551e`.

Divisions rose from 1,200 to 1,210 nonblank lines on 2026-12-10. It rose to 1,416 on 2026-12-13 for lead-to-worker messaging and the ownership regression test. Grant `b-20261214-0306-f48f` covers bug `b-20261214-0211-be8a`.

By 2027-01-13, move the duplicated Herdr worker, caller, and reply fakes from `test_lead_owns_pane` and `test_message_retries_cross_space_send_to_owned_idle_worker` into one shared helper in `test_divisions.py`. Keep all eight ownership cases. Preserve the refusal, retry with `--outside`, and delivered receipt sequence. Bring divisions to 1,400 nonblank lines or fewer. Allow no further divisions budget increase before 2027-01-13 or before the redesign lands. Route any new module to the owner.

Overseer approved redesign of agent_ops.offload: agent-practice: 2026-12-13: "Resolve named hosts once across validation and placement. Target 1425 lines by 2027-01-13, or report the measured shortfall."

Overseer approved redesign of tests.offload-keep-local: agent-practice: 2026-12-13: "Share CLI setup and keep all cases. Target 270 lines by 2027-01-13, or report the measured shortfall."

Lead brief `b-20261214-0440-37b4` records both grants and cites expert brief `b-20261214-0440-72a2`.

Overseer approved redesign of agent_ops.clean: agent-practice: 2026-12-14: "By 2027-01-13, split the clean module, for example by moving waiting-worker holds and expiry reporting out of the main reap path, so agent_ops.clean measures at or under 1271 budget lines, or file a brief recording why it cannot."

The clean raise to 1364 keeps worker panes open while they wait on the lead or a merge (bug b-20261214-0351-55e1). Lead decision `b-20261214-0416-6cb1` grants it on expert brief `b-20261214-0422-8a61`, and lead briefs `b-20261214-0424-0269` and the practice:ovr rerun request of 2026-12-14 set the condition.

Overseer approved redesign of agent_ops.clean: agent-practice: 2026-12-14: "Fold the footer and dispatch holds into the existing clean redesign."

Overseer approved redesign of tests.clean: agent-practice: 2026-12-14: "Fold the active-worker regression tests into the existing clean redesign."

Lead brief `b-20261214-0734-21fe` raises the measured clean source cap to 1391 and confirms both redesign scopes. Expert brief `b-20261214-0736-b9fd` verifies those exact scopes. Lead brief `b-20261214-0728-89e4` grants the clean test cap of 1350.

Overseer approved redesign of agent_ops.clean: agent-practice: 2026-12-15: "Fold merged run-unit pane cleanup (clean_run_units.py and clean_run_unit_state.py) into the existing clean redesign."

Overseer approved redesign of tests.clean: agent-practice: 2026-12-15: "Fold merged run-unit pane cleanup regression tests into the existing clean redesign."

Lead decision `b-20261215-0316-ab4d` (closed under `sprawl-within-remit`, expert brief `b-20261215-1142-3779`) raises `agent_ops.clean` to 1559 and `tests.clean` to 1567 for merged run-unit pane cleanup (`h-20261215-0245-fa7a`).

Overseer approved redesign of agent_ops.dispatch: agent-practice: 2026-12-15: "Fold --priority option into existing dispatch_worker.py (lead-approved raise 857 -> 859, expert b-20261215-1425-8fcf)."

Overseer approved redesign of agent_ops.dispatch_queue: agent-practice: 2026-12-15: "Extract dispatch_queue_cli.py within agent_ops.dispatch_queue and fold offload local fallback + queue priority controls (lead-approved raise 1259 -> 1425, expert b-20261215-1425-8fcf)."

Overseer approved redesign of agent_ops.codex_launch: agent-practice: 2026-12-14: "Redesign check due 2027-01-13: confirm codex_launch returns under 655 or record why not."

Lead brief `b-20261214-0434-85f3` records the approval on December 14 UTC and cites expert brief `b-20261214-0433-d01c`. The existing launch verifier owns initial dispatch and spawn prompt submission under the existing module and import boundaries.

Overseer approved redesign of agent_ops.oversee: agent-practice: 2026-12-14: "Review an oversee layout split by 2027-01-13. Allow no further oversee budget raise before then."

The oversee redesign grant is recorded in lead brief `b-20261214-0454-ba38` and draws on expert brief `b-20261214-0454-7e6f`. The grant covers the sidebar layout recovery on dispatch `d-20261214-0443-465e` and was recorded on December 14 UTC.

Overseer approved redesign of agent_ops.merge_holds: agent-practice: 2026-12-14: "By 2027-01-13, review the live-link walk and merge receipt checks within the existing module and consolidate repeated dispatch test setup. Keep the observe, enforce, and pinned-tip regressions."

Overseer approved redesign of agent_ops.offload_return: agent-practice: 2026-12-14: "By 2027-01-13, review the receipt transfer and branch return together. Consolidate offload return test fixtures toward 470 lines while preserving the binary transfer, malformed receipt, and rollback cases. Keep the test cap at 522 until the redesign lands."

Overseer approved redesign of agent_ops.tools: agent-practice: 2026-12-14: "By 2027-01-13, review the shared verifier and Git helpers with their existing callers. Keep the receipt mode and diagnostic handling shared and preserve the distinct pre-brief and merge bases."

Lead grant `b-20261214-0807-c8ca` and expert review `b-20261214-0807-cf8a` cover these three redesigns, six measured O2 caps, and two file registrations within existing modules.

Overseer approved redesign of agent_ops.cleanup: agent-practice: 2026-12-14: "Redesign due 2027-01-13: split tmp policy out of agent_ops.cleanup or record why not."

Overseer approved redesign of agent_ops.cleanup: agent-practice: 2026-12-16: "Keep the 2027-01-13 redesign checkpoint for the 1,800-line cap after guarded worktree auto-pruning. Split temporary-directory policy out of cleanup or record why it stays."

Overseer approved redesign of tests.cleanup-worktrees: agent-practice: 2026-12-16: "Review the 1,415-line worktree test cap at the 2027-01-13 redesign checkpoint and preserve the pruning safety regressions."

Lead grant `b-20261216-1805-d815` records both caps and the new pruning module for handoff `h-20261216-1614-6804`. Decision `b-20261216-1809-b7ae` and expert review `b-20261216-1811-4273` record both redesign scopes.

Overseer approved redesign of agent_ops.pane_tmp: agent-practice: 2026-12-14: "Redesign due 2027-01-13: review whether pane_tmp should split reader/policy from pane allocation, or record why not."

Lead briefs `b-20261214-0424-09d0` and `b-20261214-0430-f3e2` record the cleanup and pane temporary directory approvals. Expert briefs `b-20261214-0422-e51d` and `b-20261214-0429-134e` support them.

Overseer approved redesign of agent_ops.sprawl_approvals: agent-practice: 2026-12-14: "By 2027-01-13, review splitting the delegation-kind checks from the export checks and tighten the cap to the measured result. No further sprawl_approvals raise before then."

Lead decision `b-20261214-1025-9485` and expert review `b-20261214-1024-f72a` cover the measured 1527 cap for owner rulings `b-20261214-0919-81d3` and `b-20261214-0922-11b5`.

Overseer approved redesign of agent_ops.desks: agent-practice: 2026-12-15: "Fold consolidated unread inbox wakes into the existing desks redesign."

Overseer approved redesign of agent_ops.handoffs: agent-practice: 2026-12-15: "Fold --new/--since-last-wake, batch ack, and pending-dispatch state-transition dedupe into the existing handoffs redesign."

Overseer approved redesign of agent_ops.wake: agent-practice: 2026-12-15: "Fold wake_inbox.py and wake_notified.py consolidated inbox wakes into the existing wake redesign."

Overseer approved redesign of tests.message-pointer: agent-practice: 2026-12-15: "Fold consolidated inbox wake and pending-dispatch dedupe regression tests into the existing message-pointer test budget."

Lead-approved dispatch `d-20261215-1431-dbf0` (expert brief `b-20261215-1429-2d69`) charters `wake_inbox.py` and `wake_notified.py` in `agent_ops.wake` and raises `agent_ops.wake` to 776, `agent_ops.desks` to 1178, `agent_ops.handoff_cli_parser` to 84, `agent_ops.handoffs` to 838, and `tests.message-pointer` to 423 for landing `e85d1ed`.

Overseer approved redesign of agent_ops.desks: agent-practice: 2026-12-15: "Fold combined host_pin, GAP-01/02, and GAP-04/05/06 desk changes (1209 measured lines) into the 2027-01-13 redesign review."

Overseer approved redesign of agent_ops.dispatch: agent-practice: 2026-12-15: "Fold host_pin desk/chat override integration (865 measured lines) into the 2027-01-13 dispatch redesign."

Overseer approved redesign of agent_ops.divisions: agent-practice: 2026-12-15: "Fold GAP-04/05/06 brief-wake centralization (1424 measured lines) into the 2027-01-13 divisions redesign."

Overseer approved redesign of agent_ops.garden: agent-practice: 2026-12-15: "Fold GAP-01/02 garden-escalate and digest wake changes (1143 measured lines) into the 2027-01-13 garden redesign."

Overseer approved redesign of agent_ops.handoffs: agent-practice: 2026-12-15: "Fold GAP-01/02 garden-escalate handoff queueing (780 measured lines) into the 2027-01-13 handoffs redesign."

Overseer approved redesign of agent_ops.leader_lifecycle: agent-practice: 2026-12-15: "Fold GAP-04/05/06 Stop-hook wake_stop_brief hook (1666 measured lines) into the 2027-01-13 leader_lifecycle redesign review."

Overseer approved redesign of agent_ops.offload_return: agent-practice: 2026-12-15: "Fold GAP-05 expired remote dispatch blocker wake (562 measured lines) into the 2027-01-13 offload_return redesign."

Overseer approved redesign of agent_ops.offload_return: agent-practice: 2026-12-16: "Decision b-20261216-1931-fa75 and expert review b-20261216-1932-7495 include the remote expiry fix and the 577-line cap in the 2027-01-13 offload return review."

Overseer approved redesign of agent_ops.prompts: agent-practice: 2026-12-15: "Fold GAP-01 Startup Snapshot escalation link (608 measured lines) into the 2027-01-13 prompts redesign review."

Overseer approved redesign of agent_ops.quota_select: agent-practice: 2026-12-15: "Fold host_pin pin resolution (473 measured lines) into the 2027-01-13 quota_select redesign review."

Lead decision `b-20261216-2342-e0c2` grants the 570-line cap under the routine Sprawl delegation. Independent review `b-20261216-2342-c499` verified the Antigravity model defaults and the measured budget.

Overseer approved redesign of agent_ops.quota_select: agent-practice: 2026-12-16: "redesign:agent_ops.quota_select"

Keep the January 13, 2027 redesign checkpoint for quota selection, including the Antigravity defaults for garden, review, and investigate.

Overseer approved redesign of agent_ops.wake: agent-practice: 2026-12-15: "Fold GAP-01/02 wake queue delivery changes (585 measured lines) into the 2027-01-13 wake redesign."

Overseer approved redesign of tests.garden: agent-practice: 2026-12-15: "Fold GAP-01/02 garden escalation and digest wake regression tests (915 measured lines) into the 2027-01-13 garden test redesign."

Overseer approved redesign of tests.message-pointer: agent-practice: 2026-12-15: "Fold GAP-04/05 desk-pointer and wake regression tests (352 measured lines) into the 2027-01-13 message-pointer test redesign."

Overseer approved redesign of tests.offload-return: agent-practice: 2026-12-15: "Fold GAP-05 offload return wake assertions (534 measured lines) into the 2027-01-13 offload-return test redesign."

Overseer approved redesign of tests.offload-return: agent-practice: 2026-12-16: "Decision b-20261216-1931-fa75 and expert review b-20261216-1932-7495 include the remote expiry regressions and the 558-line cap in the 2027-01-13 test review. Keep the 470-line target and regression coverage."

Lead decision `b-20261215-1436-6cde` (expert attestation `b-20261215-1435-0dd5`, prior review `b-20261215-1408-ce57`) records all 29 Sprawl grants for the merged three-branch worktree (`d-20261215-1408-0a9e`).

Overseer approved redesign of agent_ops.message_pointer: agent-practice: 2026-12-15: "Charter pure-stdlib sibling message_focus_idle.py inside agent_ops.message_pointer for focused-pane idle >= 60s inbox pointer delivery (h-20261215-1442-5680) and review at the 2027-01-13 redesign checkpoint."

Overseer approved redesign of tests.message-pointer: agent-practice: 2026-12-15: "Fold focused-pane idle >= 60s inbox pointer regression tests (h-20261215-1442-5680) into the 2027-01-13 message-pointer test redesign."

Lead decision `b-20261215-1514-0ad4` (expert brief `b-20261215-1513-872f`) grants the `agent_ops.message_pointer` raise to 269 (with `message_focus_idle.py` chartered) and both redesign records for `d-20261215-1442-8293`; lead decision `b-20261215-1522-f396` (expert brief `b-20261215-1521-73b9`) raises `tests.message-pointer` to 588 after rebasing onto `9076bba`.

Overseer approved redesign of agent_ops.desks: agent-practice: 2026-12-15: "Charter desk_rearm.py inside agent_ops.desks for waking idle/done division desks with unworked handoffs or unread inbox notices (h-20261215-1538-dcb9) and review at the 2027-01-13 redesign checkpoint."

Overseer approved redesign of tests.message-pointer: agent-practice: 2026-12-15: "Fold idle/done desk rearm regression tests (h-20261215-1538-dcb9) into the 2027-01-13 message-pointer test redesign."

Lead decision `b-20261215-1619-ef37` (expert brief `b-20261215-1618-a6b6`) grants the `agent_ops.desks` raise to 1362 (with `desk_rearm.py` chartered), the `tests.message-pointer` raise to 674, and both redesign records for `37f7270`.

Overseer approved redesign of agent_ops.clean: agent-practice: 2026-12-15: "Apply bounded timeouts, concurrent remote sweeps, and owner standing rule closing clean finished :ao panes while preserving tracked worktrees (h-20261215-1623-1591) and review at the 2027-01-13 redesign checkpoint."

Overseer approved redesign of agent_ops.clean: agent-practice: 2026-12-16: "Keep the 2027-01-13 split checkpoint and the target of 1271 budget lines or fewer, with a brief explaining any shortfall."

Lead decision `b-20261216-2028-75b9` and expert brief `b-20261216-2030-d29e`
carry the stale agy worker pane cleanup into that review. The measured 1805-line
cap is covered by `b-20261216-2022-097b`.

Overseer approved redesign of agent_ops.cleanup: agent-practice: 2026-12-15: "Cache per-sweep tmp-guard Herdr/process/socket evidence and protect zero-commit waiting worktrees (h-20261215-1623-1591) and fold into the 2027-01-13 tmp-policy split review."

Overseer approved redesign of agent_ops.pane_tmp: agent-practice: 2026-12-15: "Accept optional post-walk confirm callback in tmp_eligible for prefilter-then-confirm sweep checks (h-20261215-1623-1591) and review at the 2027-01-13 pane_tmp split review."

Overseer approved redesign of tests.cleanup: agent-practice: 2026-12-15: "Fold tmp-guard caching and zero-commit waiting worktree regression tests (h-20261215-1623-1591) into the 2027-01-13 cleanup test review."

Lead decision `b-20261215-1713-53f1` (expert brief `b-20261215-1713-a6f5`) grants the measured budget raises (`agent_ops.clean` 1559->1731, `agent_ops.cleanup` 1559->1602, `agent_ops.pane_tmp` 997->1013, `tests.clean` 1567->1727, `tests.cleanup` 510->549) and redesign records for `d-20261215-1623-ed5b`.

Overseer approved redesign of agent_ops.desks: agent-practice: 2026-12-15: "Lead decision b-20261215-1455-e4e7 (expert b-20261215-1454-d5de) grants measured 1292 lines for desk_ready.py (ready-work auto-wake, zero new cross-module edges)."

Overseer approved redesign of agent_ops.division_status: agent-practice: 2026-12-15: "Keep the 1,635-line cap through 2027-01-14. Review the boundary between status reporting and ready-work selection by then. The report must distinguish an unavailable Herdr agent inventory from a successful empty inventory."

Overseer approved redesign of agent_ops.division_status: agent-practice: 2026-12-16: "Decision b-20261216-1931-fa75 and expert review b-20261216-1932-7495 include the ready-work regressions and the 1769-line cap in the 2027-01-14 status and ready-work boundary review."

Lead decision `b-20261215-1848-4d02` records the redesign on expert brief
`b-20261215-1849-de98`. The standing handoff tests fit their existing cap.

Lead decision `b-20261215-2010-c772` and expert brief `b-20261215-2011-c7e1`
raise the division status cap to 1,703 lines for waiting-plan filtering and
regression tests. The January 14 review still applies.

Overseer approved redesign of agent_ops.division_status: agent-practice: 2026-12-16: "Lead decision b-20261216-2018-e89d and expert brief b-20261216-2017-45a7 grant a 1,848-line cap for the read-only dashboard inventory and the landed ready-work tests. Keep the January 14, 2027 review of the status and ready-work boundary."

Overseer approved redesign of agent_ops.merge_holds: agent-practice: 2026-12-15: "By 2027-01-13, review the live-link walk, merge receipt checks, and exact-key ready-work decision brief and hold lookup within the existing module. Consolidate repeated dispatch test setup and keep the observe, enforce, pinned-tip, and exact-key ready-work regressions."

Lead decision `b-20261215-2017-14b0` and expert brief `b-20261215-2018-6dcf`
refresh the January 13 review. The measured 681-line cap and the lookup import
are covered by `b-20261215-2010-c772`.

Overseer approved redesign of tests.decision-workflow: agent-practice: 2026-12-15: "30-day redesign approval for d-20261215-1926-ce4d (commit d1b5e47, oversee inbox spam regressions)"

Lead decision `b-20261215-1933-e0ec` records the grant under delegation
`b-20261213-1704-8cf7` with expert brief `b-20261215-1934-c0e2`. Keep the
613-line cap and review by 2027-01-14 whether the notice lifecycle replay
should move to a focused suite.

Overseer approved redesign of agent_ops.codex_trust: agent-practice: 2026-12-15: "Lead decision b-20261215-1930-5e98 on expert brief b-20261215-1929-4898 approves separate hook-file validation and project provenance for Codex hook preflight."

Overseer approved redesign of agent_ops.offload: agent-practice: 2026-12-15: "Lead decision b-20261215-1930-5e98 on expert brief b-20261215-1929-4898 approves running the Codex hook preflight on the target host through the existing SSH launch path."

Overseer approved redesign of agent_ops.handoff_cli_parser: agent-practice: 2026-12-15: "redesign:agent_ops.handoff_cli_parser"

Overseer approved redesign of agent_ops.list_views: agent-practice: 2026-12-15: "redesign:agent_ops.list_views"

Lead decision `b-20261215-2135-a1b7` records both scopes for `2f3a478` under delegation `b-20261213-1704-8cf7`. Expert review `b-20261215-2134-5e1b` verified that the parser owns the mutually exclusive priority flags and that list views own priority filtering, ordering, and display.

Overseer approved redesign of agent_ops.decisions: agent-practice: 2026-12-15: "Allow the temporary 1,066-line cap for persisted scan notices. Keep the January 13, 2027 deadline and 970-line target. Preserve notice delivery for new and revised briefs and suppression after acknowledgment."

Overseer approved redesign of tests.codex_trust: agent-practice: 2026-12-15: "Consolidate repeated host and SSH setup in test_codex_project_hooks.py toward the prior 726-line cap. Preserve the command assertions, modern preflight results, and legacy retry success and failure."

The lead recorded both grants against decision `b-20261215-2317-9a39` and expert review `b-20261215-2318-92a7`.

Overseer approved redesign of agent_ops.garden: agent-practice: 2026-12-16: "Include the former standalone inbox check in the January 13, 2027 Garden redesign. The approved budget is 1,816 nonblank lines."

Overseer approved redesign of tests.garden: agent-practice: 2026-12-16: "Include the former standalone inbox regression tests in the January 13, 2027 Garden redesign. The approved budget is 1,352 nonblank lines."

Lead decision `b-20261216-0502-b0da` and expert review `b-20261216-0505-a123` record both redesign scopes.

Overseer approved redesign of agent_ops.divisions: agent-practice: 2026-12-16: "redesign:agent_ops.divisions"

Overseer approved redesign of agent_ops.handoff_records: agent-practice: 2026-12-16: "redesign:agent_ops.handoff_records"

Overseer approved redesign of agent_ops.handoffs: agent-practice: 2026-12-16: "redesign:agent_ops.handoffs"

Overseer approved redesign of tests.handoffs: agent-practice: 2026-12-16: "redesign:tests.handoffs"

Periodic-wake audit #3 grants for `11e355d` record lead decision `b-20261216-0725-0742`, expert review `b-20261216-0727-2c62`, and delegation `b-20261213-1704-8cf7`.

Overseer approved redesign of agent_ops.desks: agent-practice: 2026-12-16: "Lead decision b-20261216-0245-f0a9 and expert brief b-20261216-0242-a76a grant the measured 1583-line cap for ready-work wake fingerprint gating (22f976b rebased onto master). The 2027-01-13 redesign checkpoint remains in force."

Overseer approved redesign of agent_ops.stop_defer: agent-practice: 2026-12-16: "Lead decision b-20261216-1122-467d and expert review b-20261216-1123-06bf approve the 663-line cap for passive worker events. The 69 added lines are all in test_stop_defer.py."

Overseer approved redesign of agent_ops.dispatch_queue: agent-practice: 2026-12-16: "Lead grants b-20261216-1158-3ef0 and b-20261216-1217-bf77 (expert b-20261216-1157-3dea) approve the 1484-line cap and agent_ops.review_backpressure import for Loop Engineering P5 (h-20261216-0252-beb0)."

Overseer approved redesign of agent_ops.decisions: agent-practice: 2026-12-16: "Allow the 1,100-line cap for Oversee recovery wake suppression under b-20261216-1927-7e36. Keep the January 13, 2027 review and the 970-line target."

Overseer approved redesign of agent_ops.message: agent-practice: 2026-12-16: "Allow the 1,670-line cap for passive Oversee completion reports under b-20261216-1927-7e36. Include the route in the January 13, 2027 receipts and stale escalation review."

Overseer approved redesign of tests.decision-workflow: agent-practice: 2026-12-16: "Allow the 675-line cap under b-20261216-1927-7e36. Include the recovery wake regressions in the January 14, 2027 replay review."

Overseer approved redesign of tests.message: agent-practice: 2026-12-16: "Allow the 1,270-line cap under b-20261216-1927-7e36. Include the passive completion regression in the January 13, 2027 message review."

Lead decision `b-20261216-1929-1e14` records these four redesign scopes on expert
review `b-20261216-1931-60e0`.

## What each condition asks for

| Module | Until 2027-01-13 | Due by 2027-01-13 |
|---|---|---|
| `agent_ops.dispatch` | No budget raise | Release grant validation moves from `dispatch_release.py` into `agent_ops.release` |
| `agent_ops.message` | The measured closed-worker increase approved on 2026-12-14 | A split plan for receipts and stale escalation. Route any proposed new module to the owner. |
| `tests.message-receipts` | Keep the closed-worker regressions in the existing test file | Specify where receipt tests belong in the split plan. |
| `agent_ops.cli` | Only measured lead grants | The cli redesign in [the cli redesign waiver](2026-12-13-cli-redesign-waiver.md) |
| `agent_ops.handoffs` | The measured 774-line cap approved on 2026-12-14 | Notice formatting and dependency-brief lookup move to `handoffs_orders.py`, standing-order list formatting moves to `agent_ops.list_views`, and handoffs is back to 770 lines or fewer |
| `agent_ops.wake` | The measured 562-line cap approved on 2026-12-14 | Wake redesign preserves the follow-up regression coverage |
| `agent_ops.clean` | Only measured lead grants | The clean module is split, for example moving waiting-worker holds and expiry reporting out of the main reap path, so it measures 1271 budget lines or fewer; otherwise a brief records why it cannot |

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
|---|---|---|---|---|
| New modules or packages | 0 | 0 | 0 | |
| New external services or daemons | 0 | 0 | 0 | |
| New protocols or wire formats | 0 | 0 | 0 | |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines, estimated | 0 | 0 | 0 | |

## Library search

not needed: this plan records approvals and changes no code

Overseer approved redesign of agent_ops.dashboard_tui: agent-practice: 2026-12-16: "Lead decision b-20261216-2138-8c7f and expert brief b-20261216-2143-2334 cover 691 lines for the action form, replay, and terminal restoration. The confirmation, polling, and transport code now live in separate files."

Overseer approved redesign of agent_ops.merge_holds: agent-practice: 2026-12-16: "Lead decision b-20261216-2138-8c7f and expert brief b-20261216-2143-2334 cover the 825-line dashboard ceiling and the split between the ledger codec and the hold commands. Keep the January 13, 2027 review."

Overseer approved redesign of agent_ops.decisions: agent-practice: 2026-12-16: "Redesign grant b-20261216-1929-1e14 stays in force. Lead decision b-20261216-2138-8c7f grants 1,493 lines for dashboard decisions and receipts, as reviewed in b-20261216-2143-2334. Keep the January 13, 2027 deadline and the 970-line target."

Overseer approved redesign of agent_ops.dispatch_worktree: agent-practice: 2026-12-16: "Redesign grant b-20261216-1016-d135 stays in force. Lead decision b-20261216-2138-8c7f grants up to 972 lines for dashboard landing lock checks, as reviewed in b-20261216-2143-2334. Keep the January 13, 2027 deadline and the 760-line target."

Overseer approved redesign of agent_ops.desks: agent-practice: 2026-12-16: "Lead decision b-20261216-2343-483e and expert review b-20261216-2342-4394 approve 1,636 lines for the Oversee wake adapter. Review the adapter in the desks redesign by January 15, 2027."
