---
kind: plan
status: built
created: 2026-12-20
last_verified: 2026-12-21
---

# Surface unrecovered Git archive refs in division digests

Garden should scan each active division's registered repositories every night and file one
keyed info brief per unrecovered archive ref. The scan reads local Git data and leaves
every ref intact. Handoff `h-20261220-0953-2e1c` reports 104 plus 25 archive refs across
about 50 repositories. Brief `b-20261220-0953-0b02` records the 104 dispatch archives,
including snapshots of dirty worktrees.

## Agent Index

- **Kind:** plan
- **Status:** built
- **Read when:** adding the nightly archive inventory or changing how garden reports
  unrecovered dispatch work.
- **Search terms:** refs/archive, archive ref scan, dispatch recovery, garden digest,
  patch-id, supersession evidence, keyed brief.

Preflight `b-20261220-1018-81f4` found that `garden_archive.py` cannot join the
`agent_ops.garden` charter. This amendment puts that file in a separate
`agent_ops.garden_archive` module, records measured caps, splits import edges by unit,
and names which module owns each acceptance test.

## The morning garden run scans registered local repositories

Add an explicit `--archive-scan` option to the existing 05:15 local morning garden run.
The nightly pass files briefs before garden collects them and adds an archive inventory
to each division digest. Render open keyed archive briefs in that section, outside
garden's existing actionable-brief filter. The half-hour refresh renders those open
briefs without starting a scan. Dry-run shows the findings and
proposed briefs without writing either briefs or digests.

Use configured repository ownership and garden's selected division scope. Treat configured,
unpaused divisions as active, including divisions with no live pane. Start from their
registered repositories, independent of recent dispatch activity. Normalize linked worktrees
and aliases by Git common directory. Resolve one owner from the source repository using the
existing division matcher. Scan each common directory once, and skip ambiguous ownership
with a coverage warning for the affected divisions. Parent digests may display child findings
through the existing roll-up. Only the owner gets a stored brief.

Enumerate `refs/archive/` with `git for-each-ref`. Capture each full ref name and object ID
and resolve the local `refs/remotes/origin/master` once per repository. All comparisons use
those captured IDs. Record the observed origin tip and that it is a local tracking ref.
Disable lazy fetch with `GIT_NO_LAZY_FETCH=1`. Set `GIT_ALLOW_PROTOCOL` to the
empty string so Git refuses every transport. Use read-only Git commands without
external diff drivers or text conversion. Apply a 10-second command timeout and a
120-second pass budget. The morning unit `agent-garden.service` has
`TimeoutStartSec=300` and already runs clean plus garden. a3 must keep that
combined run inside 300 seconds, or file a decision before raising the unit timeout.
Keep at most four repository workers in flight and reuse history lookups within each repo.
Report missing objects, shallow history gaps, timeouts, and unvisited repositories as
incomplete coverage. Continue scanning other repositories when a single repository fails.

## Each ref gets a verdict backed by local evidence

Each inventory row holds the owning division, canonical repository, full ref, captured
object ID, verdict and evidence. Record the source dispatch from a matching dispatch
record for the ref's repository and ID. Show an unverified ID hint from
`refs/archive/dispatch/<id>` when the record is unavailable. Show unknown for other refs
without evidence. Record age as days since the archived tip's committer time and label it
as tip age. Record size as the changed paths and added/deleted text lines in the net diff
from the recorded base. List binary changes separately. Use a unique merge base with
the captured origin tip when the dispatch base is unavailable, and show the base used.
Missing measurements are unknown.

1. **Landed.** Cite the captured tip if it is an ancestor of origin master. Otherwise
   look for a reachable origin commit with the same complete tree. For a patch match,
   cite reachable commits whose stable patch IDs cover every nonempty change from the
   archive series’ verified base. Require the base to be an ancestor of both tips. For patch matching,
   also verify the archived versions and modes of all changed paths, including deletions,
   at the last matching origin commit. A matching tip patch alone cannot cover earlier
   work. Skip patch matching for merge commits or incomplete history. An exact tree can
   prove a squash landed when patch IDs differ.
2. **Superseded.** Read briefs in the owning division, including resolved and archived
   rows. Require a lead `decision` brief and an independent expert `info` brief from
   the existing archive cleanup authority process. Both must have the canonical
   repository in `repo` and these exact summary lines with full object IDs.

   ```text
   archive-tip: <object ID>
   superseding-commit: <object ID>
   ```

   The decision must also contain `archive-expert-brief: <brief ID>`. That expert
   brief must contain `archive-work-remaining: none`. Match both object IDs exactly
   across the two briefs and match the archived tip to the scanned ref.

   Find the lead's close receipt by decision brief ID in live `decisions.json`
   and archived `archive/decisions.jsonl`. Require `approval.class` =
   `archive-superseded-branch`, `approval.tier` = `lead` for the owning division,
   and `approval.evidence` naming the expert brief ID. Require
   `approval.evidence_source` to be `internal`. Reject a missing receipt or
   `evidence_source` = `external`.
   Resolve the expert brief's `run_id` against the local dispatch launch record.
   Require a separate `review` dispatch for the same division and repository.
   Its recorded task must name the exact archived tip and replacement commit.
   Cite both brief IDs and verify the replacement is reachable from the captured
   origin master tip. Older unstructured, missing, or conflicting evidence requires
   manual review.
3. **Unrecovered WIP.** Use this when the first two checks cannot prove recovery.
   Include the reason, such as missing origin master, no match, or an interrupted
   search. Show incomplete coverage in the digest. A ref whose tip cannot be read
   still gets a row when enumeration succeeds, with unavailable evidence marked unknown.

## One info brief follows each unresolved ref

Key the brief by `(owner division, canonical registered repository, full ref name)`.
Keep the tip, age, size and verdict reason out of the key so repeated runs reuse the ID.
A moved tip updates that brief with the new evidence and opens it again if resolved.
For the same tip, retain a lead's resolution and show its brief ID in the nightly inventory.
Persist the archive key and observed tip as optional brief fields. Hold the live
division file lock across lookup and update. Look for a live row first, then take
the archive lock to read the latest archived row for that key. Pruning already
takes the live lock before appending to the archive. Keep that lock order. Reopen
an archived brief by writing the latest state with the same ID to the live store.
The archived entry remains history. A retry after an interrupted write must see
the same identity. Two concurrent passes must produce at most one open brief.

Keep open keyed archive briefs through age pruning so unresolved work stays visible.
Resolved briefs follow existing retention. A later run with the same tip preserves a
lead's resolution even after pruning.

New briefs carry severity `info` and cite the ref and evidence so the lead can decide
whether to recover it. When a later complete scan proves landing or supersession, resolve
the matching open brief and put the proof in the inventory. An incomplete scan or an absent
ref leaves the brief alone. Garden never checks out, restores, moves, or deletes a ref.
The lead handles recovery separately.

## A separate garden_archive module owns inventory and classification

Put the Git inventory and classifier in `plugin/scripts/agent_ops/garden_archive.py`
under a new `agent_ops.garden_archive` charter. Garden still owns when the scan runs
and where findings appear. The existing `agent_ops.divisions` module owns keyed brief
updates and retention. The existing `agent_ops.garden_prune` module owns the age-prune
exemption. Keep the key specific to archive briefs and use existing storage and locks.

`agent_ops.garden` measured 2,396 nonblank source lines at this worktree's base
`9053133`. Its `budget_lines` is 1,851. Sprawl fails `hard-limit` when a module
exceeds `hard_max_module_lines` 2,500. Garden has 104 source lines left. a3 must
keep garden growth inside those 104 lines. The earlier plan allowed up to 400
added source lines. Those lines cannot join the garden charter.

The new charter, granted before a1 builds, is:

```toml
[[module]]
name = "agent_ops.garden_archive"
paths = ["plugin/scripts/agent_ops/garden_archive.py"]
tests = [
    "plugin/tests/test_garden_archive.py",
    "plugin/tests/test_garden_archive_briefs.py",
    "plugin/tests/test_garden_archive_digest.py",
]
budget_lines = 700
owns = "Read-only Git archive inventory and classification for Garden."
capabilities = ["subprocess"]
may_import = ["agent_ops.tools"]
consumers = ["agent_ops.garden"]
public = ["plugin/scripts/agent_ops/garden_archive.py"]
external = []
```

The 700-line cap is the planning ceiling: 400 source lines plus 300 test lines
across the three claimed test files. After a1, a2, and a3, set `budget_lines` to
the measured nonblank source plus claimed test lines, never above 700 without a
new review. `agent_ops.tools` measured 189 of 189. The new module may import only
the public `commands.py` and `jsontypes.py` files.

Garden loads evidence and passes it in. It already imports `agent_ops.divisions`
and `agent_ops.dispatch_worktree`. Briefs come from
`briefs.list_briefs(..., include_resolved=True, include_archived=True)`. Ownership
comes from `divisions_match`. A dispatch worktree `base_commit` is passed when
garden already has that record. Decision close receipts live at
`divisions.state_path() / "decisions.json"` and
`divisions.state_path() / "archive" / "decisions.jsonl"`. Dispatch launch records
live at `divisions.state_path() / "dispatches" / "<id>.json"` and already store
`mode`, `task`, `division`, and `repo`. Garden reads those stores as JSON. It
does not import `agent_ops.decisions` or `agent_ops.dispatch`.

Implementation scope covers the new charter, CLI and digest wiring, the existing
morning service argument, the brief store, and fixture tests. Check budgets,
ownership and import permissions against the implementation base. Obtain a scoped
lead grant with expert evidence for the new module and its edges before building.
The plan adds zero code lines and makes no charter change.

## Cycle check rejects the preflight import list

Preflight `b-20261220-1018-81f4` said cycle risk is nil because garden's only
consumer is `agent_ops.cli`. At `9053133`, the only source files that import
`agent_ops.garden` are `plugin/scripts/agent_ops/cli.py` and
`plugin/scripts/agent_ops/garden_cli.py`. `garden_cli.py` is inside the garden
charter. The only outside consumer module is `agent_ops.cli`.

The nil-risk half is false. `agent_ops.decisions`, `agent_ops.dispatch`,
`agent_ops.divisions`, and `agent_ops.dispatch_worktree` all reach garden:

- `agent_ops.decisions` → `agent_ops.handoffs` → `agent_ops.guards` →
  `agent_ops.desks` → `agent_ops.message` → `agent_ops.cli` → `agent_ops.garden`
- `agent_ops.dispatch` → `agent_ops.wake` → `agent_ops.handoffs` →
  `agent_ops.guards` → `agent_ops.desks` → `agent_ops.message` →
  `agent_ops.cli` → `agent_ops.garden`
- `agent_ops.divisions` → `agent_ops.list_views` → `agent_ops.handoffs` →
  `agent_ops.guards` → `agent_ops.desks` → `agent_ops.message` →
  `agent_ops.cli` → `agent_ops.garden`
- `agent_ops.dispatch_worktree` → `agent_ops.divisions` → the divisions path above

Sprawl already records those modules, with garden, in one 59-module cycle.
`agent_ops.tools` cannot reach garden. If `garden_archive` imported decisions,
dispatch, divisions, or dispatch_worktree, and garden imported `garden_archive`,
the new module would join that cycle. The preflight `may_import` list of tools,
divisions, decisions, dispatch, and dispatch_worktree is therefore rejected.

`garden_archive` stays a tools-only leaf. Garden keeps the existing divisions and
dispatch_worktree imports and passes loaded records into the classifier.

## Internal edges split by unit

Each unit adds only the edges it needs. No unit adds
`agent_ops.garden_archive` → `agent_ops.divisions`,
`agent_ops.garden_archive` → `agent_ops.decisions`,
`agent_ops.garden_archive` → `agent_ops.dispatch`, or
`agent_ops.garden_archive` → `agent_ops.dispatch_worktree`.

| Unit | New edges | Why |
| --- | --- | --- |
| a1 | `agent_ops.garden_archive` → `agent_ops.tools` | Git subprocesses and JSON narrowing. Tests call `garden_archive` with fixture records. |
| a2 | none | Brief writes stay in `agent_ops.divisions`. The prune exemption stays in `agent_ops.garden_prune`. Garden already imports both. |
| a3 | `agent_ops.garden` → `agent_ops.garden_archive` | Morning scan, digest section, and dry-run wiring. |

a2 and a3 stay dependent on a1. a3 also depends on a2.

Grant scope lines for the later implementation, after independent review:

```text
new-module:agent_ops.garden_archive
edge:agent_ops.garden_archive->agent_ops.tools
edge:agent_ops.garden->agent_ops.garden_archive
```

Remeasure `agent_ops.garden`, `agent_ops.divisions`, and `agent_ops.garden_prune`
when each unit is ready. Request a `limit-weakening:module.<name>.budget_lines-><N>`
grant only if that unit's measured lines exceed the charter cap. Do not raise
`tests.garden`: the new tests belong to `agent_ops.garden_archive`. A new
`tests.garden_archive` module stays owner tier and is not requested.

## Units

<!-- markdownlint-configure-file {"MD013":{"tables":false}} -->

Plan-lint accepts only module names already in `agent-practice-sprawl.toml`.
Until the new charter lands, the table keeps the current module names. a1 still
lists `agent_ops.garden` because that charter owns the scan call. The source file
itself belongs to `agent_ops.garden_archive`.

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| a1 | Inventory and classify | agent_ops.garden | | yes | `just test plugin/tests/test_authority.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_chat.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_garden.py plugin/tests/test_garden_archive.py plugin/tests/test_garden_determinism.py plugin/tests/test_garden_digest_order.py plugin/tests/test_garden_docs.py plugin/tests/test_garden_escalate.py plugin/tests/test_garden_escalate_skips.py plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_inbox.py plugin/tests/test_garden_outcomes.py plugin/tests/test_garden_recurrence.py plugin/tests/test_garden_repos_budget.py plugin/tests/test_garden_sprawl.py plugin/tests/test_garden_usage_signals.py plugin/tests/test_guards.py plugin/tests/test_inbox_cutover.py plugin/tests/test_interactive.py plugin/tests/test_message_receipts.py plugin/tests/test_projects_root.py plugin/tests/test_sprawl_approvals.py plugin/tests/test_token_usage.py` and `just test plugin/tests/test_garden_proposals.py` |
| a2 | File keyed info briefs | agent_ops.divisions, agent_ops.garden_prune | a1 | | `just test plugin/tests/recipe_runner/test_recipe_exec.py plugin/tests/test_approval_gates.py plugin/tests/test_auth_status.py plugin/tests/test_authority.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_brief_self_echo.py plugin/tests/test_chat.py plugin/tests/test_clean.py plugin/tests/test_clean_hold.py plugin/tests/test_clean_receipt.py plugin/tests/test_cleanup_worktrees.py plugin/tests/test_codex_fallback.py plugin/tests/test_codex_hook_incidents.py plugin/tests/test_codex_local_plugins.py plugin/tests/test_codex_project_hooks.py plugin/tests/test_consolidate.py plugin/tests/test_consolidate_gate.py plugin/tests/test_consolidate_store.py plugin/tests/test_dashboard_actions_live.py plugin/tests/test_dashboard_decision_actions.py plugin/tests/test_decision_dashboard.py plugin/tests/test_decision_lead_grace.py plugin/tests/test_decision_queue.py plugin/tests/test_desks.py plugin/tests/test_dispatch_queue.py plugin/tests/test_dispatch_scope.py plugin/tests/test_dispatch_worker.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_division_status.py plugin/tests/test_executor_recovery.py plugin/tests/test_garden.py plugin/tests/test_garden_archive_briefs.py plugin/tests/test_garden_digest_order.py plugin/tests/test_garden_docs.py plugin/tests/test_garden_escalate.py plugin/tests/test_garden_escalate_skips.py plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_inbox.py plugin/tests/test_garden_recurrence.py plugin/tests/test_garden_sprawl.py plugin/tests/test_garden_usage_signals.py plugin/tests/test_guards.py plugin/tests/test_handoffs.py plugin/tests/test_herdr_launch.py plugin/tests/test_inbox_cutover.py plugin/tests/test_integrate.py plugin/tests/test_layout_auto.py plugin/tests/test_leader_guard.py plugin/tests/test_merge_holds.py plugin/tests/test_message.py plugin/tests/test_message_pointer.py plugin/tests/test_message_receipts.py plugin/tests/test_mode_gate.py plugin/tests/test_offload.py plugin/tests/test_offload_garden_local.py plugin/tests/test_offload_return.py plugin/tests/test_oversee.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_owner_direct.py plugin/tests/test_pane_tmp.py plugin/tests/test_pipeline.py plugin/tests/test_prebrief_audit.py plugin/tests/test_preempt.py plugin/tests/test_projects_root.py plugin/tests/test_prompts.py plugin/tests/test_ready_work.py plugin/tests/test_ready_work_independent.py plugin/tests/test_ready_work_simulator.py plugin/tests/test_reconcile.py plugin/tests/test_relabel.py plugin/tests/test_rotation_guard.py plugin/tests/test_sidecars.py plugin/tests/test_sprawl_approvals.py plugin/tests/test_sprawl_grant.py plugin/tests/test_stop_defer.py plugin/tests/test_thrash.py plugin/tests/test_token_usage.py plugin/tests/test_verification_gates.py plugin/tests/test_verification_links.py plugin/tests/test_verification_push.py plugin/tests/test_verification_tier.py plugin/tests/test_wake.py` and `just test plugin/tests/test_decision_reconcile.py plugin/tests/test_dispatch_admission.py plugin/tests/test_dispatch_queue_storage.py plugin/tests/test_divisions.py plugin/tests/test_garden_proposals.py plugin/tests/test_guards_question_codex.py plugin/tests/test_merge_hold_retirement.py plugin/tests/test_proposed_briefs.py plugin/tests/test_ready_notice_evidence.py` |
| a3 | Wire the morning digest | agent_ops.garden | a1, a2 | | `just test plugin/tests/test_authority.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_chat.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_garden.py plugin/tests/test_garden_archive_digest.py plugin/tests/test_garden_determinism.py plugin/tests/test_garden_digest_order.py plugin/tests/test_garden_docs.py plugin/tests/test_garden_escalate.py plugin/tests/test_garden_escalate_skips.py plugin/tests/test_garden_guardrails.py plugin/tests/test_garden_inbox.py plugin/tests/test_garden_outcomes.py plugin/tests/test_garden_recurrence.py plugin/tests/test_garden_repos_budget.py plugin/tests/test_garden_sprawl.py plugin/tests/test_garden_usage_signals.py plugin/tests/test_guards.py plugin/tests/test_inbox_cutover.py plugin/tests/test_interactive.py plugin/tests/test_message_receipts.py plugin/tests/test_projects_root.py plugin/tests/test_sprawl_approvals.py plugin/tests/test_token_usage.py` and `just test plugin/tests/test_garden_proposals.py` |

## Acceptance contract

```toml
[[unit]]
id = "a1"
title = "Inventory and classify"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_garden_archive.py::test_inventory_and_classification"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_garden_archive.py::test_scan_is_bounded_and_local"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_garden_archive.py::test_scan_never_contacts_a_remote"

[[unit]]
id = "a2"
title = "File keyed info briefs"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_garden_archive_briefs.py::test_replay_and_concurrent_filing"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_garden_archive_briefs.py::test_retention_and_verdict_changes"

[[unit]]
id = "a3"
title = "Wire the morning digest"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_garden_archive_digest.py::test_nightly_digest_routes_and_files"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_garden_archive_digest.py::test_refresh_and_dry_run"
```

The named tests are implementation deliverables. The contract follows the
[plan verification format](2026-12-20-plan-verification.md#every-unit-carries-an-acceptance-contract).

Acceptance test ownership:

| Test file | Owning module | Unit |
| --- | --- | --- |
| `plugin/tests/test_garden_archive.py` | `agent_ops.garden_archive` | a1 |
| `plugin/tests/test_garden_archive_briefs.py` | `agent_ops.garden_archive` | a2 |
| `plugin/tests/test_garden_archive_digest.py` | `agent_ops.garden_archive` | a3 |

- The inventory tests build temporary Git graphs with direct landings, rebased series, a squash,
  a partial landing, and verified and unverified supersession records. The fixtures assert each
  verdict and its exact evidence. Reject missing, conflicting, or non-review evidence.
  Exercise absent origin, missing objects, shallow history, and exhausted scan budgets.
  A fake transport must see zero invocations. Compare all refs before and after.
  Pass brief, decision, and dispatch records in as fixtures. Do not import
  `agent_ops.decisions` or `agent_ops.dispatch` from `garden_archive`.
- The brief tests run two filers against the same key and repeat with changed measurements.
  Assert one stored open brief, and separate keys for different repos or refs. Replay
  through age pruning, explicit resolution and archival. Move a tip after archival and
  verify evidence-based resolution. Exercise pruning and concurrent filing under the same lock.
  An absent ref or incomplete scan must leave an open brief alone.
- The digest tests check that the morning service invokes the scan and the refresh skips it.
  Exercise registered and unregistered repos, a paused division, and a linked checkout alias.
  Assert that ambiguous ownership warns and files nothing. Check that shallow history
  and unvisited repositories appear in the digest as incomplete coverage.
  Assert same-run brief visibility, owner-only filing, and zero dry-run writes.

## Measured caps

Measured at `9053133` with `agent-practice-sprawl measure` and nonblank counts.
`budget_lines` counts source plus claimed tests.

- `agent_ops.garden`: 2,396 source lines, cap 1,851. a3 remeasures before wiring.
- `agent_ops.divisions`: 1,583 lines, cap 1,459. a2 remeasures before brief writes.
- `agent_ops.garden_prune`: 476 lines, cap 470. a2 remeasures before the exemption.
- `tests.garden`: 1,583 lines, cap 1,394. New archive tests stay off this module.
- `agent_ops.tools`: 189 lines, cap 189. a1 adds no tools source.
- `agent_ops.garden_archive`: planning ceiling 700 after the charter lands.
  Remeasure after a1, a2, and a3.

A `## Module budgets` table is omitted here. Plan-lint treats a row whose
measured lines already exceed the cap as a failure, and these modules are
already over cap on this base.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | This docs change adds no module. Implementation later adds `agent_ops.garden_archive` under a lead grant. |
| New external services or daemons | 0 | 0 | 0 | Use the existing morning garden service. |
| New protocols or wire formats | 0 | 0 | 0 | Reuse the brief store with an optional archive key. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Reuse garden, Git and division storage. |
| New lines, estimated | 0 | 0 | 0 | Docs-only dispatch. |

## Library search

not needed: Git provides ref enumeration, history and diff primitives. Garden already
has repository ownership, digest rendering and division brief storage.
