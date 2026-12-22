---
kind: plan
status: partial
created: 2026-12-20
last_verified: 2026-12-22
---

# Measure Agent Ops hooks and jobs without collecting payloads

<!--markdownlint-configure-file {"MD013":{"tables":false,"code_blocks":false}}-->

Record one small exit row per covered operation. Reuse systemd for service
totals and Linux pressure stall information (PSI) for host and cgroup context.
Use isolated before/after runs to decide whether each optimization saves
resources and preserves behavior.

The hook import fix landed and improved both latency and memory. It missed
both targets, and a later change met the latency one. Review this plan in a separate dispatch before the lead brings
the remaining build choices to the owner. Existing holds apply to every
candidate, including profiling, cleanup, integration, and installation.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** measuring hook or job cost, changing tick execution, indexing
  cleanup state, or reusing remote Herdr observations.
- **Search terms:** operation telemetry, hook import, tick CPU, peak RSS, PSI,
  systemd accounting, dry-run parity, remote Herdr snapshots.

## Goal

Measure the cost of hooks and jobs and require behavior parity before
crediting any savings.

## Baselines and open questions

Handoff `h-20261220-1154-c70a` requests this plan. Independent review
`b-20261221-0511-b5d5` covers source blob
`d702d7d625fc680fa84a1cd0891ac0d11eec3288`.
This revision specifies
future scratch passes. No replay has run for this revision.

### Installed baseline

Brief `b-20261220-1153-0f8c` describes an observation on installed
`8b8fc68`. The event ledger had no operation durations or CPU fields, and the
usage ledger tracked model tokens. The tick service's journal accounted for
nine commands together. It recorded no I/O accounting.

The brief counted 422 ticks over 24 hours. Wall time was 28.3 s at p50, 39.0 s
at p90, and 59.1 s at p99. CPU time was 19.7 s at p50 and totaled 2.5 CPU-hours.
Peak memory was 112 MiB at p50 and 666 MiB at p99. Twelve runs swapped. Host
memory PSI avg300 was 6.0% some and 3.8% full while the observed tick cgroup
reported zero memory pressure. These observations cannot attribute host
stalls to tick.

Three sampled ticks pointed to cleanup as the largest cost. The brief also
estimated 38 SSH calls per tick and an eager CLI import of about 0.49 s per
invocation. Profile state scans and remote calls separately before assigning
savings to either. Use an authorized disposable runner for profiling when the
worker guard or ptrace policy blocks it. A blocked profile stays unmeasured.

### Candidate a landed after the measured patch missed its targets

The landing brief `b-20261220-1722-75ef` records `6572a98` on master, a
cherry-pick of `0073ecc`. The latter's gate brief
`b-20261220-1302-0679` reports medians from 11 interleaved runs under load
31–35 on Claude worker PreToolUse. The reported numbers describe the
pre-cherry-pick candidate. They establish a comparison point,
with deployment and current-head performance still to be measured separately.

| Measure | Before | Landed patch evidence | Original target |
| --- | ---: | ---: | ---: |
| Imported Agent Ops modules | 276 | 99 | Existing regression cap of 110 after landing |
| Hook import time | 234 ms | 115 ms | <60 ms |
| Hook import peak RSS | 35.0 MiB | 26.5 MiB | <15 MiB |
| PreToolUse wall time | 230 ms | 165 ms | Record separately |
| PreToolUse peak RSS | 35.1 MiB | 26.9 MiB | Record separately |

All 500 replay cases matched byte for byte, including 166 denials.
`plugin/tests/test_hook_imports.py` checks that the hook skips the heavy
modules. The remaining `token_usage` and `scope_gate` splits require their
own design scope per `b-20261220-1302-914b`. Reproduce the miss at the
reviewed base before considering another hook change. Any native entry
proposal needs separate scope and the same replay contract.

### A hook call with no run now takes under 60 ms

Measured on 2026-12-22 with Python 3.15.3 on the reference host, alternating
before and after, medians of 21 runs of the shipped command. Instructions are
user-space counts for the hook and its children. They hold steady under load,
where times do not. "Before" is `d53c7a6`. At a load average of 24 a call took
44 to 52 ms of CPU and wall time, against 78 to 112 ms before.

| Event, no run | Before | After | Peak RSS before | Peak RSS after |
| --- | ---: | ---: | ---: | ---: |
| PreToolUse | 534 M | 320 M | 24.4 MiB | 16.2 MiB |
| PostToolUse | 485 M | 265 M | 24.3 MiB | 15.8 MiB |
| UserPromptSubmit | 591 M | 267 M | 25.6 MiB | 16.0 MiB |
| Stop | 719 M | 365 M | 26.5 MiB | 16.6 MiB |
| Codex PreToolUse | 1319 M | 320 M | 25.5 MiB | 16.2 MiB |

The floor is 50 M instructions and 10.7 MiB for a bare interpreter, and 142 M
and 13.8 MiB once it has loaded the standard modules every event uses. The
original targets were for importing the hook, which now peaks at 13.4 MiB. For a
whole call use 17 MiB, since 15 MiB leaves Agent Ops itself about 1 MiB.
A session bound to a run costs more: PreToolUse went from 617 M to 477 M and
25.0 to 21.1 MiB. It also starts git and checks the unit claim.

Python 3.15 or later is needed for the full gain. On 3.14 PreToolUse went from
463 M to 404 M.

### Live hook collection is not worth turning on

One telemetry row adds about 3 M instructions to a hook, down from 8 M. At a
load average of 30 that was 0.9 to 1.1 ms of CPU at p50 and 1.2 to 1.5 ms at
p95 over 40 pairs per event, so it misses the 1 ms p95 budget. The 100-pair
replay kept every response and state file identical, and failed the same
budget. What remains is loading the writer, checking the dedicated mount and
one locked append. The rows also start after the interpreter and the hook have
loaded, so they miss the interpreter and most import time. Nothing shipped
rotates or expires the segments, so collection would stop when they fill.

Keep `AGENT_OPS_TELEMETRY` unset for hooks. Pin hook cost with
`plugin/tests/test_hook_imports.py`, and turn collection on only for a bounded
diagnostic session.

## Architecture

### One exit row per operation

Use a fixed registry of operation names and bounded enum values. Register
hook event stages, CLI subcommands, and tick steps at their entry points.
A top-level CLI run owns one row. An in-process tick can also emit child
step rows under a local invocation ID. Rollups report those levels separately.

| Field | Meaning |
| --- | --- |
| `v`, `op`, `kind` | Schema version, registered operation name, and hook, CLI, tick-step, or job. |
| `source`, `division` | Registered adapter and configured division enums, with `unknown` when unavailable. |
| `start_ns`, `elapsed_ns` | UTC start timestamp and elapsed time from a monotonic clock. |
| `boot_id`, `start_mono_ns` | Local boot identifier and monotonic start for same-host overlap. |
| `user_us`, `sys_us` | Start-to-end process user and system CPU deltas. |
| `peak_rss_kib` | Linux process lifetime high-water mark for one-operation processes. Null for shared-process steps. |
| `status`, `exit_code` | Stable completion class and numeric exit code when known. |
| `invocation` | Local opaque run identifier where parent and child records need joining. |

Capture measurements around the existing entry point. Where recording starts
after interpreter startup, label the result as entry-to-exit in metadata and
measure process startup separately in the harness. Report CPU spent in
subprocesses through systemd totals or direct child measurement. In-process
step CPU can include concurrent threads. Its RSS high-water mark cannot
identify which step allocated memory.

Count completed intervals active at each observed start in the same boot and
operation class. Use half-open intervals in monotonic time. Include the
derived count and the observation window in rollups. Crashes, dropped
writes and intervals outside the captured segments make it a lower bound.
The brief suggested a lock-free active counter. A shared file increment
needs atomic read-modify-write and crash recovery. Exit intervals avoid
that dependency on the hook path.

Accept only registered enums and bounded integers. Require nonnegative
timestamps, elapsed time, CPU deltas and RSS, with null for unavailable
measurements. Bound the exit code to supported process statuses. Validate
the local boot UUID and a locally generated opaque invocation ID against
fixed formats. Resolve division from trusted local configuration and use
`unknown` for unowned jobs. Reject unregistered strings. Keep out prompts,
input, output, arguments, paths, session and pane IDs, remote names,
exception text and environment values.

### Systemd and PSI provide the wider view

Use the existing systemd invocation and journal metadata for service-level
elapsed time, CPU usage, peak cgroup memory, and swap where available. Keep
cgroup memory peak separate from process RSS. Keep accounting fields null
when unsupported. Group service restarts and failures by invocation, including
timeout, OOM and signals visible to systemd.

Use separate scratch scopes with memory and CPU accounting for profiling
individual steps when that isolation matches the question. In production,
keep the tick's accounting at the service and record step CPU and wall time
in process. Reconcile step CPU only when the measurements share an invocation,
comparable boundaries and disjoint intervals. Compare summed in-process CPU
to process-tree CPU for that service invocation. Report the residual as
unattributed CPU, including children or startup where unmeasured. Never
add the parent CLI row to its child rows or mix RSS with cgroup peaks.
Keep inherited subprocess and timeout semantics under test.

Sample `/proc/pressure/{cpu,memory,io}` and the service cgroup's pressure files
at service boundaries when available. Record deltas of cumulative `some`
and `full` microseconds for the same boot and cgroup lifetime. Keep host
averages as context. Treat missing files, cgroup replacement, and counter
resets as unknown. Align comparisons by host and time window. A coincident
pressure increase alone cannot establish cause.

## Tech Stack

Use Python process resource, clock, JSON and file APIs, Linux systemd
accounting and PSI, and the existing Agent Ops maintenance schedule.

## Global Constraints

Use scratch fixtures for all replay and profiling in this plan. Keep
collection disabled until the isolated proof passes and rollout is
authorized. Existing build, cleanup, integration and install holds apply.

### Bound the write path and the stored data

Package the collector with Agent Ops and keep it off by default until the
isolated proof passes and rollout is authorized. Start with the supported
Linux host. Use the existing state-directory resolver and a private local
directory with mode 0700. Store `ops.jsonl`, rotations, and daily summaries
with mode 0600. Avoid shared mounts and reject symlink targets.

Write one bounded UTF-8 record per completion using one append syscall
on a local filesystem. Use a pre-opened or safely opened destination.
Skip per-row sync, hook-side directory creation, retries, rotation and
error output. Open
relative to a verified private directory without following links. Check
the opened descriptor for a regular file, expected UID, mode 0600 and a
single link. Check the directory UID and mode 0700. Any open, validation
or write failure preserves the original exit and tool decision.

Frame each append as a leading newline, one bounded JSON object and a
trailing newline in the same syscall. The reader ignores empty separators
and rejects incomplete, invalid or oversized rows. The next leading
newline lets a good append survive a preceding short write. A caught
exception can emit a generic failure row. An abrupt exit can leave no row.

Use one stable lock file for append admission, rotation and recovery
metadata. A writer tries the lock once without waiting. While holding it,
verify the active inode and check that its current length plus the entire
frame fits within 16 MiB. Hold the lock through the append. Contention,
missing active storage or insufficient space drops the row. A paused writer
can delay rotation. Maintenance leaves the active segment in place if it
cannot acquire the lock. This gives zero size overshoot at any writer count.

Limit raw storage to six segment slots total, including the active segment
and every pending or sealed segment. Each slot is at most 16 MiB. Keep one
published summary snapshot and at most one temporary replacement, each at
most 15 MiB. Reserve the remaining 2 MiB of the 128 MiB envelope for the
lock and filesystem overhead. Require a dedicated local filesystem with a
128 MiB allocation ceiling or an equivalent enforced quota. Verify the
ceiling and available space before enabling the pilot. Keep one live
maintenance job per host. Rotation only opens a replacement in a free raw
slot, and aggregation may use only the reserved temporary slot. Close
descriptors before unlink so retired files cannot keep space charged.

On startup, reconcile filenames, sizes and used space under the admission
lock before writers resume. Count all surviving raw files and temporary
files, including those from interrupted maintenance. Recover the published
snapshot before discarding an abandoned temporary file. If the state is
ambiguous, the quota is absent, any limit is exceeded, or the next required
slot or reserve is unavailable, stop collection until maintenance restores
a verified state. Preserve unprocessed raw data when publication is
blocked. Report stalled maintenance and known coverage and retention gaps
on the next successful pass. Aim to retain raw rows for seven days and
aggregates for 30 days within the envelope. Keep disabled pilot data only
for the approved retention period.

Assign raw segments increasing sequence numbers. On rotation, sync the raw
segment and its directory entry before admitting writes to the replacement.
A crash may lose unsynced active rows. Mark affected summaries provisional
while sealing or processing is deferred. Process sealed segments in order.
Store the highest contiguous processed sequence with the aggregate snapshot.
Reject unexplained gaps and choose the next sequence from the published
watermark and surviving raw files so restart cannot reuse an identity.

Sync the complete temporary snapshot, rename it over the published snapshot,
then sync the containing directory before expiring any raw segment it
covers. Sync the directory after deletions. If publication or its directory
sync fails, retain the raw inputs. On restart, validate and sync the
surviving published snapshot and directory before using its watermark to
expire raw rows. Retry from the first unprocessed segment. This makes a
crash after durable publication and before raw deletion harmless to counts.

Test repeated rotation with deferred sealing until all raw slots are full.
Restart at capacity and verify that recovery honors both reserves and
never opens an extra segment. Crash before rename, between rename and
directory sync, after directory sync, and during raw deletion. Verify that
each recovered contribution appears once and that undurable publication
leaves its inputs available.

Nightly aggregates use UTC day, operation, kind, adapter, authenticated
division and outcome as their keys. Boot and invocation IDs stay in local
raw rows. Report row and sample counts, known coverage, p50/p90/p99 elapsed,
CPU totals and available memory peaks. Mark p99 provisional below 100
observations. Keep rows and aggregates local during the pilot.

## Prove collection overhead and coverage

Start with Claude Code worker PreToolUse and all nine steps of the
`agent-ops-tick.service` fixture on an isolated Linux runner representative
of the reference host. Run the nine existing separate command processes before
unit b. Collect one exit row in each command process and measure whole
process startup separately. The Agent Practice lead owns the schema and
enable decision. The Agent Ops maintenance job owns rotation, loss alerts
and summaries. The lead owns disable and rollback using the prior copied
artifact. Collection stays disabled pending isolated proof and authorization.

Pair enabled and disabled runs from the same revision, with alternating
order and identical inputs. Use at least 100 pairs per included native
event and write condition. Calculate p50 and p95 of enabled-minus-disabled
elapsed deltas within each stratum. Require both below 1 ms on the normal
write path. Compare fresh-process module names through the first response
and require zero newly loaded modules. Exercise contended, full and
unwritable destinations and require identical decisions and exits. Require
less than 0.5% added process-tree tick CPU over at least 30 pairs, calculated
as summed CPU delta divided by summed disabled CPU. Benchmark separately
from profiling.

Count expected rows from completed registered entries in the harness,
with one row per completed PreToolUse invocation and one per completed
command entry, nine for a normally completed tick. The pilot expects no
parent tick row or shared-process step rows. Require zero missing, corrupt
or duplicate rows in normal runs. In fault cases require control-flow
parity, account for each injected loss, and verify the next good row after
a short write. Report production coverage as unknown wherever
no independent denominator exists. Keep collection off for any scope that
misses its budget.

Inventory Claude Code, Codex, Grok and Antigravity manifests and installed
adapter paths. The pilot excludes other event/adapter routes, unbound hooks,
direct CLI calls and other units and hosts. Record these as exclusions.
Before widening coverage, prove each supported event with a native fixture,
including deny and stop responses and managed and unbound sessions. Record
routes that bypass the common guard and stages the adapter does not support.

Inventory direct CLI calls, Garden, maintenance, dispatch, run tick and
cleanup, and division timers and cron jobs. For Agent Practice, General
Staff, Sys and each configured division, record owner, host, adapter or
unit, event or command, accounting source, fixture and coverage gap.
Start with existing unit accounting for other repos. Any wrapper or wider
coverage needs the affected division's agreement and scope. Publish no
per-division payloads or inferred coverage claims.

## Units

Each unit requires separate review and build scope. The checks name pending
deliverables where their files do not exist yet. From the candidate working
tree, set `BASE` to its pinned build parent SHA and resolve consumer tests with
`agent-practice-sprawl test-select --root . --base "$BASE" --format json`.
Verify that the selector compares the candidate changes against that parent.
Save the parent SHA and selector result in the receipt. Expand and sort the
test globs and confirm collection with `just test --collect-only`. Pass the
files to `just test`. Exclude helper-only modules that collect no tests.
Run the full suite if the selector returns full. Review the final command
against the changed charters and their declared consumers before running it.
The check cells retain literal paths in Markdown comments for plan lint.
Those paths include helper imports checked by lint. Use the reviewed
selector and collection step to generate the actual pytest command.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| t | Pilot collector. Overhead and coverage gates apply. Enable and rollout held. | agent_ops.hook, agent_ops.cli | | yes | Pending `just test plugin/tests/test_ops_telemetry.py`, selected consumer tests <!-- lint paths: plugin/tests/test_release_drift.py plugin/tests/test_retirement_config.py plugin/tests/test_hook_imports.py plugin/tests/test_wake.py plugin/tests/_claims_helpers.py plugin/tests/_decision_helpers.py plugin/tests/_hook_helpers.py plugin/tests/recipe_runner/test_recipe_exec.py plugin/tests/test_adhoc.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_brief_self_echo.py plugin/tests/test_chat.py plugin/tests/test_claims.py plugin/tests/test_cleanup.py plugin/tests/test_codex_config.py plugin/tests/test_config.py plugin/tests/test_consolidate.py plugin/tests/test_consolidate_gate.py plugin/tests/test_decision_dashboard.py plugin/tests/test_decision_queue.py plugin/tests/test_desks.py plugin/tests/test_dispatch.py plugin/tests/test_dispatch_queue.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_divisions.py plugin/tests/test_executor_recovery.py plugin/tests/test_fleet.py plugin/tests/test_garden.py plugin/tests/test_garden_determinism.py plugin/tests/test_guards.py plugin/tests/test_handoffs.py plugin/tests/test_hook.py plugin/tests/test_host_clean.py plugin/tests/test_host_pin.py plugin/tests/test_hosts.py plugin/tests/test_inbox_cutover.py plugin/tests/test_integrate.py plugin/tests/test_isolation.py plugin/tests/test_layout_auto.py plugin/tests/test_leader_guard.py plugin/tests/test_merge_holds.py plugin/tests/test_message.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_mode_gate.py plugin/tests/test_offload.py plugin/tests/test_offload_default.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_schedule.py plugin/tests/test_offload_sync.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pause_resume_notices.py plugin/tests/test_pipeline.py plugin/tests/test_plugin_scope.py plugin/tests/test_prebrief_audit.py plugin/tests/test_preempt.py plugin/tests/test_quota_select.py plugin/tests/test_ready_work.py plugin/tests/test_reconcile.py plugin/tests/test_relabel.py plugin/tests/test_rotation_guard.py plugin/tests/test_scope_gate.py plugin/tests/test_skeleton_stall.py plugin/tests/test_spawn.py plugin/tests/test_sprawl_grant.py plugin/tests/test_standing_desk.py plugin/tests/test_stop_defer.py plugin/tests/test_summary.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py plugin/tests/test_transcript_archive.py plugin/tests/test_units.py plugin/tests/test_usage_breakdowns.py plugin/tests/test_verification_contract.py plugin/tests/test_verification_links.py plugin/tests/test_verification_run.py -->, replay t and `just ci` and `just test plugin/tests/_unit_integration_helpers.py plugin/tests/test_artifact_store.py plugin/tests/test_brief_audit.py plugin/tests/test_brief_reconcile.py plugin/tests/test_build_monitor.py plugin/tests/test_dispatch_admission.py plugin/tests/test_dispatch_preview.py plugin/tests/test_inbox_hooks.py plugin/tests/test_plan_reports.py plugin/tests/test_proposed_briefs.py plugin/tests/test_release_fleet.py plugin/tests/test_release_inspect.py plugin/tests/test_release_transport.py plugin/tests/test_unit_scope.py plugin/tests/test_owner_direct.py plugin/tests/test_verification_full.py` |
| a | Reproduce historical results. Follow-up requires both import targets and parity. Separate scope held. | | | no | `just test plugin/tests/test_hook_imports.py`, replay a and `just ci` |
| b | Reuse one interpreter for nine steps. Require service parity and CPU gain. Build held. | agent_ops.cli | t | no | Pending `just test plugin/tests/test_tick_parity.py`, selected consumer tests <!-- lint paths: plugin/tests/test_release_drift.py plugin/tests/test_retirement_config.py plugin/tests/test_wake.py plugin/tests/_claims_helpers.py plugin/tests/_decision_helpers.py plugin/tests/recipe_runner/test_recipe_exec.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_brief_self_echo.py plugin/tests/test_chat.py plugin/tests/test_claims.py plugin/tests/test_cleanup.py plugin/tests/test_codex_config.py plugin/tests/test_consolidate.py plugin/tests/test_consolidate_gate.py plugin/tests/test_decision_dashboard.py plugin/tests/test_decision_queue.py plugin/tests/test_desks.py plugin/tests/test_dispatch.py plugin/tests/test_dispatch_queue.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_pause.py plugin/tests/test_divisions.py plugin/tests/test_executor_recovery.py plugin/tests/test_fleet.py plugin/tests/test_garden.py plugin/tests/test_garden_determinism.py plugin/tests/test_handoffs.py plugin/tests/test_host_clean.py plugin/tests/test_host_pin.py plugin/tests/test_inbox_cutover.py plugin/tests/test_integrate.py plugin/tests/test_layout_auto.py plugin/tests/test_leader_guard.py plugin/tests/test_merge_holds.py plugin/tests/test_message.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_mode_gate.py plugin/tests/test_offload.py plugin/tests/test_offload_default.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_schedule.py plugin/tests/test_offload_sync.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pause_resume_notices.py plugin/tests/test_pipeline.py plugin/tests/test_plugin_scope.py plugin/tests/test_prebrief_audit.py plugin/tests/test_preempt.py plugin/tests/test_quota_select.py plugin/tests/test_ready_work.py plugin/tests/test_reconcile.py plugin/tests/test_relabel.py plugin/tests/test_rotation_guard.py plugin/tests/test_skeleton_stall.py plugin/tests/test_spawn.py plugin/tests/test_sprawl_grant.py plugin/tests/test_standing_desk.py plugin/tests/test_stop_defer.py plugin/tests/test_summary.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py plugin/tests/test_transcript_archive.py plugin/tests/test_units.py plugin/tests/test_usage_breakdowns.py plugin/tests/test_verification_contract.py plugin/tests/test_verification_links.py plugin/tests/test_verification_run.py -->, replay b and `just ci` and `just test plugin/tests/_unit_integration_helpers.py plugin/tests/test_artifact_store.py plugin/tests/test_brief_audit.py plugin/tests/test_brief_reconcile.py plugin/tests/test_build_monitor.py plugin/tests/test_dispatch_admission.py plugin/tests/test_dispatch_preview.py plugin/tests/test_guards.py plugin/tests/test_inbox_hooks.py plugin/tests/test_plan_reports.py plugin/tests/test_proposed_briefs.py plugin/tests/test_release_fleet.py plugin/tests/test_release_inspect.py plugin/tests/test_release_transport.py plugin/tests/test_owner_direct.py plugin/tests/test_verification_full.py` |
| c | Index cleanup and division reads. Require parity and warm gains. Build and archive or prune held. | agent_ops.clean, agent_ops.divisions | t | no | Pending `just test plugin/tests/test_state_index_parity.py`, selected consumer tests <!-- lint paths: plugin/tests/test_retirement_config.py plugin/tests/test_consolidate_fixture.py plugin/tests/recipe_runner/test_recipe_exec.py plugin/tests/test_approval_gates.py plugin/tests/test_auth_status.py plugin/tests/test_authority.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_brief_self_echo.py plugin/tests/test_chat.py plugin/tests/test_clean.py plugin/tests/test_clean_hold.py plugin/tests/test_clean_receipt.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_codex_fallback.py plugin/tests/test_codex_hook_incidents.py plugin/tests/test_codex_local_plugins.py plugin/tests/test_codex_project_hooks.py plugin/tests/test_consolidate.py plugin/tests/test_consolidate_gate.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dashboard_decision_actions.py plugin/tests/test_decision_dashboard.py plugin/tests/test_decision_lead_grace.py plugin/tests/test_decision_queue.py plugin/tests/test_desks.py plugin/tests/test_dispatch_queue.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_status.py plugin/tests/test_executor_recovery.py plugin/tests/test_garden.py plugin/tests/test_garden_digest_order.py plugin/tests/test_garden_docs.py plugin/tests/test_garden_escalate.py plugin/tests/test_garden_escalate_skips.py plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_inbox.py plugin/tests/test_garden_recurrence.py plugin/tests/test_garden_sprawl.py plugin/tests/test_garden_usage_signals.py plugin/tests/test_guards.py plugin/tests/test_handoffs.py plugin/tests/test_herdr_launch.py plugin/tests/test_inbox_cutover.py plugin/tests/test_integrate.py plugin/tests/test_interactive.py plugin/tests/test_layout_auto.py plugin/tests/test_leader_guard.py plugin/tests/test_merge_holds.py plugin/tests/test_message.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_mode_gate.py plugin/tests/test_offload.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_return.py plugin/tests/test_oversee.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pane_tmp.py plugin/tests/test_pipeline.py plugin/tests/test_prebrief_audit.py plugin/tests/test_preempt.py plugin/tests/test_projects_root.py plugin/tests/test_prompts.py plugin/tests/test_ready_work.py plugin/tests/test_ready_work_independent.py plugin/tests/test_ready_work_simulator.py plugin/tests/test_reconcile.py plugin/tests/test_relabel.py plugin/tests/test_rotation_guard.py plugin/tests/test_sidecars.py plugin/tests/test_sprawl_approvals.py plugin/tests/test_sprawl_grant.py plugin/tests/test_stop_defer.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py plugin/tests/test_verification_gates.py plugin/tests/test_verification_push.py plugin/tests/test_verification_tier.py plugin/tests/test_wake.py -->, replay c and `just ci` and `just test plugin/tests/test_decision_reconcile.py plugin/tests/test_dispatch_admission.py plugin/tests/test_dispatch_queue_storage.py plugin/tests/test_divisions.py plugin/tests/test_garden_proposals.py plugin/tests/test_guards_question_codex.py plugin/tests/test_merge_hold_retirement.py plugin/tests/test_proposed_briefs.py plugin/tests/test_ready_notice_evidence.py plugin/tests/test_owner_direct.py plugin/tests/test_consolidate_store.py` |
| d | Reuse remote reads within one tick. Require freshness and fewer remote calls. Build held. | agent_ops.clean, agent_ops.divisions, agent_ops.decisions | t, b | no | Pending `just test plugin/tests/test_tick_remote_parity.py`, selected consumer tests <!-- lint paths: plugin/tests/test_retirement_config.py plugin/tests/test_consolidate_fixture.py plugin/tests/_decision_helpers.py plugin/tests/recipe_runner/test_recipe_exec.py plugin/tests/test_approval_gates.py plugin/tests/test_auth_status.py plugin/tests/test_authority.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_brief_self_echo.py plugin/tests/test_chat.py plugin/tests/test_clean.py plugin/tests/test_clean_hold.py plugin/tests/test_clean_receipt.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_codex_fallback.py plugin/tests/test_codex_hook_incidents.py plugin/tests/test_codex_local_plugins.py plugin/tests/test_codex_project_hooks.py plugin/tests/test_consolidate.py plugin/tests/test_consolidate_gate.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dashboard_decision_actions.py plugin/tests/test_decision_dashboard.py plugin/tests/test_decision_lead_grace.py plugin/tests/test_decision_queue.py plugin/tests/test_desks.py plugin/tests/test_dispatch_queue.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_status.py plugin/tests/test_executor_recovery.py plugin/tests/test_garden.py plugin/tests/test_garden_digest_order.py plugin/tests/test_garden_docs.py plugin/tests/test_garden_escalate.py plugin/tests/test_garden_escalate_skips.py plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_inbox.py plugin/tests/test_garden_recurrence.py plugin/tests/test_garden_sprawl.py plugin/tests/test_garden_usage_signals.py plugin/tests/test_guards.py plugin/tests/test_handoffs.py plugin/tests/test_herdr_launch.py plugin/tests/test_inbox_cutover.py plugin/tests/test_integrate.py plugin/tests/test_interactive.py plugin/tests/test_layout_auto.py plugin/tests/test_leader_guard.py plugin/tests/test_merge_holds.py plugin/tests/test_message.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_mode_gate.py plugin/tests/test_offload.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_return.py plugin/tests/test_oversee.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_pane_tmp.py plugin/tests/test_pipeline.py plugin/tests/test_prebrief_audit.py plugin/tests/test_preempt.py plugin/tests/test_projects_root.py plugin/tests/test_prompts.py plugin/tests/test_ready_work.py plugin/tests/test_ready_work_independent.py plugin/tests/test_ready_work_simulator.py plugin/tests/test_reconcile.py plugin/tests/test_relabel.py plugin/tests/test_rotation_guard.py plugin/tests/test_sidecars.py plugin/tests/test_sprawl_approvals.py plugin/tests/test_sprawl_grant.py plugin/tests/test_stop_defer.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py plugin/tests/test_verification_gates.py plugin/tests/test_verification_push.py plugin/tests/test_verification_tier.py plugin/tests/test_wake.py -->, replay d and `just ci` and `just test plugin/tests/test_decision_reconcile.py plugin/tests/test_dispatch_admission.py plugin/tests/test_dispatch_queue_storage.py plugin/tests/test_divisions.py plugin/tests/test_garden_proposals.py plugin/tests/test_guards_question_codex.py plugin/tests/test_merge_hold_retirement.py plugin/tests/test_proposed_briefs.py plugin/tests/test_ready_notice_evidence.py plugin/tests/test_owner_direct.py plugin/tests/test_consolidate_store.py` |

Use post-b as the comparison base for d.
Keep the collector a leaf with a small public interface if it requires a new
charter. Keep nightly aggregation out of the hook graph. Candidate b changes
the CLI and tick service. Candidate c stays within the cleanup and division
read paths. Candidate d passes a tick-owned observation provider explicitly
to its consumers. Check actual ownership of helper and test files, and
declare `tests` and `consumers` for changed modules. Keep the hook guard
behavior and the existing unit contracts intact.

Before each build, use strict Sprawl and its plan lint against the base.
List changed paths, module line deltas, public interfaces, import edges,
and module-plus-consumer test commands. Fix packaging before proposing any
residual edge. A new charter, redesign, budget change, or exact-term
exception needs its applicable reviewed grant. For exact-term exceptions,
record the parent commit, charter blob, importing files, and review date
within 90 days. This draft spends no budget and gives no grant.

## Complexity budget

The current dispatch adds one Markdown plan.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Documentation only. |
| New external services or daemons | 0 | 0 | 0 | Documentation only. |
| New protocols or wire formats | 0 | 0 | 0 | Documentation only. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Documentation only. |
| New lines, estimated | 0 | 0 | 0 | Documentation only. |

For the later pilot, propose a 450-line collector ceiling and at most one
leaf charter. The versioned JSONL format needs a separate budget decision.
Measure candidates a–d independently. Keep the index in its own build scope.

## Library search

not needed: reuse Python's standard process resource, clock,
JSON, and file APIs, plus systemd accounting and the existing maintenance
schedule. For candidate c, compare the existing incremental dashboard scan
and the standard SQLite interface before proposing a second index design.

## Paired runs must preserve behavior

Build and track `tests/ops_telemetry_replay.py` and
`tests/fixtures/ops_telemetry/manifest.json` in the first authorized
build that needs the runner. The manifest lists case ID, input recipe and
seed, adapter, native event, role, argv, expected exit and output, ordered
effects, and allowed scratch writes. Pin full Git SHAs, fixture hashes,
runner and interpreter versions, image or runtime digest, locale and
resource limits. Pin clocks for behavior and use real clocks for timing.

The fixture matrix starts with Claude Code PreToolUse as a worker, with
pass, deny and malformed input. Pin the native command from
`plugin/hooks/hooks.json` at the artifact revision:

```bash
AGENT_RUNS_HOOK_HOST=claude python3 "${CLAUDE_PLUGIN_ROOT}/hooks/common/hook.py" PreToolUse || true
```

Point `CLAUDE_PLUGIN_ROOT` at the scratch artifact and feed fixture stdin.
Capture the Python process exit alongside the shell exit so the native
fallback cannot hide a mismatch. Historical hook replay also requires the
plain, worker, leader and staff roles across the original fixture routes
and generated command variants. Add native deny, pass, malformed and stop
cases for Codex, Grok and Antigravity before those routes can be included.
Inventory each adapter’s exact manifest argv and event route in the fixture
manifest before running it. Record unsupported adapter, role and event
cells explicitly. Tick rows cover all nine argv vectors in the reviewed
unit and list each expected effect and write in order.

| Fixture | Synthetic input and required result |
| --- | --- |
| Hook pass and deny | A bound worker runs a fixture read or requests a held operation. Match the native response and exit byte for byte. Record zero real effects in both cases. |
| Tick continuation | The incident step exits nonzero. A queued fixture run then launches through the fake and the report writes a unique marker to each stream. Require both markers absent from captured service stdout and stderr. The fake handoff returns 7. Expect all nine steps in order and final exit 7. |
| Tick timeout | The fake cleanup child blocks after a fixture write. The disposable manager terminates the invocation and child at 120 s. The receipt records partial state, no later launch or handoff and a fresh next tick. |
| Indexed state | Seed held and eligible done records beside live records. Match selected IDs, reasons and order. Apply writes in scratch and compare resulting files. Replace a file while preserving its mtime and verify the next result reflects the new content. |
| Remote observation | Script three synthetic machines with repeated read replies. Reuse a pane identifier on reconnect and add a pane after the first query. Require a fresh identity check and no stale closure. Inject one timeout at the corresponding decision read on both sides for parity. In a separate case, fail only the candidate revalidation and require no gated effect. |

Run both sides in an isolated scratch environment. Mount artifacts read-only
and allow writes only under a per-invocation clone of the fixture. Isolate
HOME, XDG paths, process and service state, and sockets from the host.
Disable network access, hide live executables and sockets, and put scripted
Herdr, SSH, systemd, messaging and launch fakes on the fixture PATH. Use a
disposable service manager inside the sandbox for signal and timeout cases.
Fail on any external call, unexpected fake call or attempted write beyond
the fixture allowlist. Assert the isolation with deliberate probes before
the replay. A dry run still needs these boundaries.

The following commands are pending runner deliverables. Each invocation
takes a distinct private receipt directory. Set `PROFILE` to `pilot`
for t, `historical` or `follow-up` for a, or `candidate` for b–d.

```bash
set -euo pipefail
: "${BASE:?full base SHA required}"
: "${CANDIDATE:?full candidate SHA required}"
: "${CASE:?use t, a, b, c, or d}"
: "${PROFILE:?fixture profile required}"
case "$CASE" in
  t) pairs=100 ;;
  a) pairs=11 ;;
  b|c|d) pairs=30 ;;
  *) exit 2 ;;
esac
receipt=$(mktemp -d "${TMPDIR:-/tmp}/ops-replay.XXXXXXXX")
runner=tests/ops_telemetry_replay.py
uv run --locked python "$runner" run --case "$CASE" --profile "$PROFILE" \
  --base "$BASE" --candidate "$CANDIDATE" \
  --fixtures tests/fixtures/ops_telemetry/manifest.json \
  --pairs "$pairs" --order alternate --output "$receipt"
uv run --locked python "$runner" verify --case "$CASE" --receipt "$receipt"
```

For t use identical base and candidate SHAs, changing only collector mode.
Also run 30 tick pairs in t using the nine separate processes. Expect one
row per completed command in each enabled run and zero rows in each
disabled run. Verification fails for missing fixtures, incomplete captures,
effect or state mismatches against the case expectation, and unmet
acceptance thresholds. Historical a records measured misses without failing receipt
verification if reproduction is otherwise complete. Keep raw inputs and
diffs mode 0600 inside mode 0700 scratch directories. Expire them after
seven days. Include only allowlisted evidence in shared receipts.

For each pair, capture exit status, stdout and stderr, planned actions,
effect calls, and the post-run state manifest where applicable. Compare
bytes for tool decisions and each stable state file. Fix volatile inputs
through fixtures. For the candidate-only revalidation failure, compare
against the separate safety expectation in d. If the runtime still emits
a generated identifier, use
a field-specific normalization with a tested bijection and keep the raw diff.
Compare destructive plans both ways, including selected IDs, reasons, and
order. Record median, p95 and all paired deltas, with CPU and peak memory
from equivalent scopes. Re-run a noisy batch and keep both receipts.

### a. Replay the hook and check the import graph

The historical comparison uses parent
`1dabd97af0d1b9dce0de788f4e9bcd0ba951a353` and landing
`6572a98eabbf6ce4a2758f1fa3b81470c2a1ba7d`. The evidence for the
49 recorded fixtures and command variants comes from
`b-20261220-1302-0679` at pre-cherry-pick commit `0073ecc`.
Their paths, hashes and generator command are unverified. Historical
reproduction stays blocked until the exact manifest and generator can be
recovered. Report missing cases as incomplete. A new synthetic corpus can
exercise future changes under its own receipt.

Require byte parity across all 500 historical cases, including stdout,
exit status and effects, and report whether each historic target was met.
Benchmark future follow-ups against their immediate parent and report
against the landed reference separately. Use fresh processes with
`-X importtime` and Linux `wait4`. Record cumulative import time, process
elapsed and peak RSS separately. Require median import under 60 ms,
median import-run peak RSS under 15 MiB, and byte parity. Require p95
end-to-end elapsed and peak RSS within 5% of the actual parent. Run the
existing import regression. Native entry and the `token_usage` and
`scope_gate` splits remain separate scopes.

### b. Preserve process and service semantics

Read `plugin/systemd/agent-ops-tick.service` at the pinned base and assert
its exact expanded argv, cwd, environment and stream routing. The baseline
executes these commands using the fixture replacement for
`%h/.local/bin/agent-ops`, in this order:

1. `codex-hook-incidents`
2. `executor-recovery`
3. `decisions tick`
4. `tick-schedule`
5. `clean --include-done`
6. `dispatch-queue drain`
7. `layout --no-home`
8. `divisions --report --refresh >/dev/null 2>&1`
9. `exec %h/.local/bin/agent-ops handoff deliver`

Replay dry-run plans where supported and writes against scratch state.
Continue after an early nonzero exit and return the final handoff exit
status. Assert that both report streams disappear from captured service
output using the fixture markers. Test signal delivery and child cancellation
at the 120 s service boundary in the disposable manager, with a child still
running and writes already made. Compare partial state and the next tick after failure.
Check output, cwd, environment and globals across repeated ticks, including
a failed step followed by a successful one.

Measure whole-service CPU, elapsed and peak cgroup memory. Measure CPU in
fresh processes to estimate the startup cost of eight interpreter starts.
The observed 0.49 s import time is elapsed. The original roughly 4 s CPU
estimate stays provisional. For each pair, subtract candidate process-tree
CPU from base process-tree CPU. Require a median saving of at least
1 CPU-second per tick, with
p95 elapsed and p95 peak cgroup memory each within 5% of base.

### c. Compare the index with a complete scan

Compare `clean --include-done --dry-run`, scratch writes from
`clean --include-done` and `divisions --report --refresh` against the
complete scan. Compare output, ordered actions and authoritative state on
cold build, warm reuse, index loss, corruption, interrupted rebuild and
restart. Generate deterministic fixture state at the installed observation
scale of 27,829 session files, 17,494 usage bindings, 13,304 usage sessions
and 4,744 dispatches. Use a fixed seed to change 1% of each population per
churn tick. Include replacements by rename, deletions, same-mtime edits,
concurrent writers and partial JSON. Interrupt at both write and publication
boundaries and require full parity on the next run.

Require evidence that an invalidation token covers every writer. Fall back
to authoritative content for every lookup lacking that evidence, including
after an interrupted rebuild. Record CPU, elapsed, peak memory, file opens
and files parsed. Count every in-scope file open attempt, including index
opens, retries and failed opens, across the same warm replay workload.
Require at least 10% fewer total warm file open attempts and 5% lower warm
median CPU. Require p95 elapsed and peak memory within 5% of the base on
cold, warm and churn runs. Archive and prune stay separately held and
need disposable fixtures and retention approval.

### d. Compare snapshot reuse with fresh reads

Inventory eligible read-only observations by host, exact query and consumer.
Start with `workspace list`, `pane list` and `agent list` in cleanup
(`clean_remote.fetch_machine` and `clean_sessions.classify_workspaces`).
Check the decision tick's `workspace list` and the division report's
`agent list` and `workspace list` for matching remote host and scope
before sharing them. Record
the call sites at the build base. Keep local, filtered and other queries
distinct. Reuse only successful complete reads within one host and tick.

Freshly read the affected pane, agent or workspace before any pane closure,
cleanup delete, decision wake or other destructive or authority-sensitive
effect. Invalidate affected host observations after launch, close, relabel
or workspace changes and on reconnect. Refetch after timeout or partial
fetch. If fresh revalidation fails, skip the gated effect and invalidate the
affected observation. Run two ticks with new and reused panes, timeouts,
partial fetches and reconnects. In parity cases, inject equivalent failures
at the reference decision read and candidate revalidation. Require identical
ordered effects and resulting state. In a separate safety case, let the
reference read succeed and fail only the candidate revalidation. Require a
recorded denial, no gated effect or dependent writes, and matching unrelated
effects in order. Compare candidate state against the fixture's denied-action
expectation on both ticks. Require a fresh successful read before any later
attempt. Record this case separately from parity.

Compare against post-b with collector mode fixed. Record logical queries,
cache hits and total remote round trips by machine and query, including
retries, failed calls and fresh checks. On stable fixtures require identical
actions, at least 10% fewer total remote calls, and at least 5% lower
median elapsed time. Require correct fresh reads and identical ordered
effects on changing parity fixtures. Apply the denial expectation to the
candidate-only failure fixture. Require p95 CPU and p95 peak memory within
5% of base. If c is included, record a separate composition parity pass.

## Evidence for independent review and rollout

For each receipt, record both SHAs, host and runner versions, fixture
revision, workload and sample counts, gate results, and unknown fields.
Put unique sentinels in fixture prompts, arguments, input, output, paths,
identifiers and environment values. Assert their absence from rows,
summaries, shareable receipts and collector errors. Keep raw parity
captures private. Include a short write followed by a good append, a
paused writer across rename, concurrent cap crossing, stalled maintenance,
crash recovery, and full and unwritable storage in the collector receipt.
Include exit
and output parity with collection enabled and disabled. Preserve existing
holds and native hook permissions throughout the proof.

This draft uses the docs-only gate. A later implementation needs module
and consumer tests, strict Sprawl, and the full repository gate. A later
install needs a separate isolated install receipt, authorized rollout, and
a disable procedure tested against the prior copied artifact. Verify live
coverage through read-only state once an install is authorized. Retention
changes and cleanup remain subject to their own approval.
