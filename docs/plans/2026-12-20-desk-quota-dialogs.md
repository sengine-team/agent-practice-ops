---
kind: plan
status: built
created: 2026-12-20
last_verified: 2026-12-21
---

# Let quota-blocked desks sleep safely

Quota-blocked desks can sleep safely without selecting a purchase option. During desk sleep,
recognize the active Antigravity quota menu and usage-limit banners. Dismiss a confirmed menu
with one Escape, verify that the desk is safe to close, and write a handoff from the division
ledger when the session cannot write one. Never select a purchase option.

## Agent Index

- **Kind:** plan
- **Status:** built
- **Read when:** implementing quota-aware desk sleep or sharing Antigravity quota menu detection.
- **Search terms:** desk sleep, Antigravity, quota limit, Escape, fallback handoff, file complexity.

## Goal

Owner handoff `h-20261220-0910-7d77` reports false “unsent typed input” on two
division desks. Oversee dismissed both menus with Escape. The selected row could be “Add AI credits.”

Keep this fix with the desk-sleep work tracked by `h-20261220-0904-ec42`. Preserve paused-desk
behavior and active-worker protection. That parent handoff also tracks idle resets and the slow
multi-desk command.

Use commit `3e9b861eb1b2871d43fbae8aadabf447c460736d` on
`dispatch/d-20261220-0949-d3b1` as patch input. Read it with `git show`. Port its fixture,
fallback note, and sleep tests into the boundaries below. The whole commit fails the strict
file-complexity gate in four files, as recorded in `b-20261220-0957-4138`.

## Architecture

### Split the four files before adding quota handling

All Python paths below are under `plugin/scripts/agent_ops/`. Keep the current CLI contracts.
Redirect internal callers with each move. Existing Herdr runners and scratch ledger paths provide
the test seams.

| File | Move and destination | Responsibility that stays |
| --- | --- | --- |
| `desk_close.py` | Move `wake_notice`, `garden`, and `decisions` to `desk_notices.py`. Point `desk_cli` at the new owner and preserve its re-exports. | Pane replacement, memory accounting, and sleep handoff lifecycle. Add the fallback writer here. |
| `desk_idle.py` | Move the visible-screen adapter to `desk_screen.py`. Move `ready_checks` to `desk_capacity.py` and update its sole caller in `desk_ready.py`. | Collect the desk view and apply the existing blockers. |
| `desk_sleep.py` | Move `ready_peer_snapshots`, `ready_capacity_epoch`, and `ready_inboxes` to `desk_capacity.py`. Point `desk_ready` at that owner. Put quota preparation in `desk_quota`. | Schedule first look, wait, and final close under the existing leader lock. |
| `herdr_trust.py` | Move `settle_startup_screen` and `_settle_banner` to `herdr_startup.py`, alongside `send_trust_and_wait` and its wait constants. Redirect the launch calls and update tests at the moved entry points. | Trust and consent classification, startup screen reading, and the existing `agy_quota_modal(runner, pane)` adapter. |

`herdr_quota_text.shows_agy_quota_modal(screen: str) -> bool` is the shared pure detector.
Reuse the draft's case and whitespace normalization. Require both the exact normalized menu title
and a keyboard-help row below the last composer divider. The row must include both “enter select”
and “esc close”. Reject old menu text above a later composer.

Startup and leader resume keep their existing read-only behavior through the adapter in
`herdr_trust`. Desk observation calls the same detector on the screen it already read.

`desk_screen` owns the visible read, question and draft checks. It also owns the screen result
`(dialog, draft, quota)`. The quota field is empty, `menu`, or `limit`. Match the menu only for
Antigravity. A confirmed menu's selection marker can resemble typed input. Check the composer
again after dismissal. Preserve owner question and unreadable-screen blockers.

For limit banners, reuse the draft's phrases and bounded last 12 nonblank lines. Exclude
composer-prefixed rows. Accept a known notice only as a standalone screen or as a
provider-specific status row anchored to the current composer.

For standalone screens, require the whole nonblank screen to match a supported notice form,
including its optional reset text. For composer screens, require a provider fixture that
identifies the status row relative to a divider and confirms that the composer is empty. Reject
generic transcript text containing the same phrases, even in the last 12 lines. Preserve actual
composer input.

The installed Sprawl lizard version, 1.26.1, gives these per-file sums. The last column
projects the draft after moving the listed functions, before adding the extra safety checks.

| File | Base | Draft | After moves |
| --- | ---: | ---: | ---: |
| `desk_close.py` | 49 | 53 | 34 |
| `desk_idle.py` | 50 | 60 | 39 |
| `desk_sleep.py` | 50 | 65 | 42 |
| `herdr_trust.py` | 50 | 51 | 31 |

`desk_ready.py` already scores 50. Keep its existing call shape. Put the moved ledger reader in
`desk_capacity.py`, whose projected score is 22.

## Tech Stack

Use the existing Python modules, Herdr runner, atomic prompt writer, pytest, and strict Sprawl.

## Global Constraints

Keep launch and resume read-only for quota dialogs. Only the desk sleep path may attempt
dismissal. Use a pane-targeted read and key command. This prevents an agent name from resolving
to a replacement pane. Keep the plan's steps scoped to the quota fix.

### Close only after rechecking the same pane

1. Keep existing preflight blockers for idle time, status, owner questions, drafts, workers,
   runs, interactive tabs, handoffs, and inbox work. Keep the existing pause rules. Let the
   wait loop recognize quota if it arrives after a normal handoff request. Dry run reads
   state and reports eligibility. Keep existing idle-clock bookkeeping.
2. Under the existing leader lock, refresh the desk and rerun blockers. Bind the menu read,
   Escape and follow-up to the same pane. If the pane has changed or cannot be verified,
   keep the desk awake. On a confirmed menu, send exactly one `esc`. A plain limit banner
   needs zero keys. Never send Enter, arrows, a menu choice, or a model prompt on this path.
3. After Escape, re-read and verify that the same leader is still eligible. Keep it awake
   on failed Escape, unreadable screen, surviving menu, question, revealed draft, or any
   new blocker. An empty composer or clear limit banner can proceed.
4. Reuse a current handoff note if one exists. Otherwise use the existing atomic note
   writer and destination. Include the desk label, quota reason, and open division handoff
   IDs in ledger order, excluding sleep requests. Include the draft's reminder to review the
   ledger and restore session-local work. Report a write failure and keep the pane open.
5. Verify the same eligible pane at the last close boundary. Use the normal sleeping tab, sleep
   receipt, and wake check for work arriving during close. Retain the regular model-written
   handoff flow for an eligible desk without quota evidence.

## Charter the new owners before implementation

Have the division lead record the independent expert review and scoped Sprawl grant before
implementation. Update `agent-practice-sprawl.toml` with the corresponding code moves. Follow
the existing protected-config review through integration.

- `agent_ops.desks` keeps its capability and consumer lists. Add `desk_notices.py`,
  `desk_screen.py`, `desk_capacity.py`, and `desk_quota.py` to its paths, and
  `plugin/tests/test_desk_quota.py` to its tests. Add `agent_ops.herdr_quota_text` to
  `may_import`. Record ownership of the desk-side quota classification and sleep checks.
  The call direction is `desk_sleep → desk_quota → desk_screen / desk_close`.
- `agent_ops.herdr_launch` adds `herdr_startup.py` to its paths. Keep its existing tests,
  consumers and capabilities. Add `agent_ops.herdr_quota_text` to `may_import`.
  `herdr_launch → herdr_startup → herdr_trust` owns startup I/O and verification.
- New `agent_ops.herdr_quota_text` owns only active Antigravity quota menu recognition.
  Set its paths to `plugin/scripts/agent_ops/herdr_quota_text.py` and tests to
  `plugin/tests/test_herdr_quota_text.py`. Set `capabilities = []` and `may_import = []`.
  Set consumers to `agent_ops.desks` and `agent_ops.herdr_launch`. Removing this leaf would
  force both callers to implement the same menu rule.
- Existing `budget_lines` are 1,636 for desks and 1,050 for Herdr launch. Keep those ceilings.
  The base has 1,170 source and 606 test lines for desks, and 655 source and 459 test
  lines for Herdr launch. Both totals already exceed the advisory ceilings.
  Estimate 120 lines for the detector charter, including 40 source and 80 test lines.
  Measure the implementation with `agent-practice-sprawl measure --json` and record
  source and test counts before and after. Include moved tests in the receiving charter.
  Return any necessary budget change to the lead with the measured delta and expert review.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 6 | 6 | 0 | Five files in existing charters and one pure detector. |
| New external services or daemons | 0 | 0 | 0 | |
| New protocols or wire formats | 0 | 0 | 0 | |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | |
| New lines, estimated | unset | 250 | 0 | Source and tests, excluding moved code. |

## Library search

not needed: the design reuses the existing screen parser and Herdr runner.

## Implementation units

Run the units in order. The named pytest nodes run with `just test <node>`. New nodes are
part of the unit that first lists them. Keep fixture tests on a fake Herdr runner.

| id | Unit | Acceptance |
| --- | --- | --- |
| 1 | Move the existing desk and Herdr responsibilities. | Existing desk, startup and rotation tests pass. Verify CLI re-exports and wake behavior. Keep every moved file within the strict complexity limits. |
| 2 | Port the shared detector and desk screen classifier. | Active Antigravity menu matches even with the purchase row selected. A later composer, missing help, non-Antigravity screen, quoted banner, unreadable screen and real draft each exercise their expected result. Extend the existing startup and standing-leader quota hold tests to assert zero menu keys. |
| 3 | Port quota-aware wait, preparation and fallback note. | Reuse the draft's three sleep cases and test a quota transition during the wait. Dry run sends no input, writes no handoff, and leaves the pane open. Reuse a current note, or verify fallback bytes and handoff IDs. Exercise failed Escape, lingering menu, unreadable screen, owner question, revealed draft, pane replacement, newly pending work, and note-write failure. Assert exact key calls, prompt absence, and that unsafe paths never close the pane. |

For each unit, run `just agent-practice-sprawl` and `just ci` on the candidate. Record both
results in the SHA-bound gate brief and require both before merge. The acceptance contract runs
the behavior checks. The repository gate runs separately from those checks.

At unit 3, sum the function complexity for each touched file in the output of
`uvx lizard==1.26.1 --csv <paths>`. Use the second CSV column for complexity and the seventh
for the file path. Record every total, require 50 or less, and preserve strict settings. Revert a
faulty unit in reverse dependency order.

Keep unit 2's desk quota classification behind its direct screen-test entry point. Enable it in
desk sleep together with quota preparation in unit 3. This keeps the regular handoff prompt path
from receiving a menu that the classifier has exempted from the draft check.

Use the normal deployment process after implementation verification.

## Acceptance contract

```toml
[[unit]]
id = "1"
title = "Split existing desk and startup responsibilities"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_clean_idle_desk_may_sleep"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_each_condition_blocks_sleep"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_observe_reads_every_condition_from_herdr_and_state"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_open_owner_question_blocks_only_when_this_desk_is_asking"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_idle_desk_with_handoff_sleeps_and_keeps_its_workspace"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_work_that_arrives_while_closing_starts_the_desk_again"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_busy_desk_is_not_slept"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_desk_without_note_is_asked_then_sleeps_when_it_writes_one"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_desk_without_a_note_stays_awake"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_dry_run_reports_without_touching_the_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_sleep_prints_each_line_as_it_happens"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_regular_activity_record_keeps_the_idle_clock_honest"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_oversee_never_resolves_as_a_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_wake_starts_only_a_sleeping_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_waking_an_awake_desk_only_lists_herdr_state"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_deliver_starts_sleeping_desk_before_queuing_the_notice"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_owner_answer_stays_queued_for_unverified_legacy_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_owner_answer_wakes_a_verified_sleeping_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_producers_wake_the_division_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_desks_status_lists_awake_and_sleeping"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_relabel_keeps_the_sleeping_marker_until_a_leader_returns"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_dispatch_queue_and_clean_wait_info_briefs_stay_quiet"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_decisions_tick_uses_3s_herdr_timeout_and_notifies_briefs_when_scan_fails"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_oversee_and_start_wrappers_flush_pointers_selectively"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_unreceivable_leader_inbox_returns_to_oversee"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_is_folder_trust_prompt_is_strict_and_rejects_unsafe_dialogs"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_trust_keys_selects_yes_for_claude_and_other_layouts"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_claude_trust_matches_below_echoed_launch_line_with_delete_rule"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_start_agent_approves_agy_folder_trust_and_waits_for_idle"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_start_agent_sends_y_for_yn_trust_and_handles_agy_ready_banner"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_start_agent_refuses_to_auto_approve_hooks_or_timeout"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_spawn_route_approves_folder_trust_and_sends_brief_with_title"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_spawn_route_keeps_brief_visible_on_non_trust_startup_prompt"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_spawn_route_reuses_existing_live_route_in_project_workspace"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_route_and_oversee_replace_and_prune_duplicate_tabs"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_oversee_approves_folder_trust_and_handles_non_trust_prompt"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_launch.py::test_host_args_maps_permissions_and_preserves_explicit_overrides"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_rotation_skips_idle_division_leader_without_sleeping"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_leader_with_delivered_handoff_queues_one_nudge_and_stays"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_busy_leader_rotates_once_it_writes_a_handoff_note"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_fresh_leader_with_handoff_note_rotates_only_after_nudge"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_failed_rotation_keeps_old_leader_and_waits_before_retrying"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_prompt_restores_recently_archived_note_and_session_state"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_rotation_aborts_when_started_session_shows_hook_review"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_rotation_switches_to_agy_neon_low_and_archives_note_after_prompt"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_rotation_respects_pins_and_excludes_grok"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_fresh_desks_use_neon_low_when_quota_is_unavailable"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_folder_trust_then_hook_review_is_not_reported_ready"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_rotation_leaves_one_canonical_leader_for_wake"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_failed_replacement_keeps_canonical_leader_and_session"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_working_leader_context_nudge_queues_a_receipt"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_leader_stop_queues_detached_division_rotation"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_codex_hook_bundle_uses_only_the_managed_launcher"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_stop_rotation_checks_current_pane_under_lock"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_explicit_codex_rotation_reports_hook_blocker"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_handoff_rotation_discards_saved_grok_pin"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_pane_bound_codex_rotation_replay"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_temporary_override_reports_rotation_blocker_and_keeps_old_leader"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_quota_modal_holds_standing_leader"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_quota_modal_requires_current_heading_and_controls"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_cached_quota_requires_a_successful_agy_score"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_quota_controls_same_conversation_resume"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_agy_startup_quota_modal_keeps_old_leader"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_targeted_quota_rotation_replays_checkpoint_and_preserves_inbox"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_resting_desk_under_the_floor_is_exhausted"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_failed_quota_rotation_removes_only_the_note_it_wrote"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_rotation_drops_a_model_the_replacement_kind_does_not_own"

[[unit]]
id = "2"
title = "Share active quota menu detection"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_quota_text.py::test_active_menu_matches_with_purchase_row_selected"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_herdr_quota_text.py::test_inactive_or_partial_menu_does_not_match"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desk_quota.py::test_screen_quota_and_blockers"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_agy_startup_quota_modal_keeps_old_leader"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_rotation_guard.py::test_quota_modal_holds_standing_leader"

[[unit]]
id = "3"
title = "Close eligible quota-blocked desks with a ledger handoff"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desk_quota.py::test_screen_quota_and_blockers"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desk_quota.py::test_quota_desk_sleeps_with_ledger_handoff"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desk_quota.py::test_current_note_is_reused"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desk_quota.py::test_quota_arriving_during_wait_sleeps_without_model_note"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desk_quota.py::test_unsafe_quota_paths_keep_desk_awake"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desk_quota.py::test_note_write_failure_keeps_desk_awake"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_clean_idle_desk_may_sleep"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_each_condition_blocks_sleep"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_observe_reads_every_condition_from_herdr_and_state"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_open_owner_question_blocks_only_when_this_desk_is_asking"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_idle_desk_with_handoff_sleeps_and_keeps_its_workspace"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_work_that_arrives_while_closing_starts_the_desk_again"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_busy_desk_is_not_slept"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_desk_without_note_is_asked_then_sleeps_when_it_writes_one"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_desk_without_a_note_stays_awake"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_dry_run_reports_without_touching_the_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_sleep_prints_each_line_as_it_happens"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_regular_activity_record_keeps_the_idle_clock_honest"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_oversee_never_resolves_as_a_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_wake_starts_only_a_sleeping_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_waking_an_awake_desk_only_lists_herdr_state"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_deliver_starts_sleeping_desk_before_queuing_the_notice"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_owner_answer_stays_queued_for_unverified_legacy_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_owner_answer_wakes_a_verified_sleeping_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_producers_wake_the_division_desk"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_desks_status_lists_awake_and_sleeping"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_relabel_keeps_the_sleeping_marker_until_a_leader_returns"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_dispatch_queue_and_clean_wait_info_briefs_stay_quiet"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_decisions_tick_uses_3s_herdr_timeout_and_notifies_briefs_when_scan_fails"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_oversee_and_start_wrappers_flush_pointers_selectively"
[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_desks.py::test_unreceivable_leader_inbox_returns_to_oversee"
```
