---
kind: plan
status: draft
date: 2026-12-14
last_verified: 2026-12-14
level: I1
---

# Garden follow-ups for approval checks, digest triage, owner chat and scratch cleanup

Enforce recorded approval rules, put urgent garden findings first, and finish the chat and scratch work left by the companion dispatch.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-14
- **Read when:** carrying out owner order h-20261214-1007-bd82 or granting this plan's module budgets.
- **Search terms:** authority enforce mode, authority-would-refuse, repeated Sprawl raises, failed user units, granted briefs, cleanup refusal owners, chat-subjects, cron isolation, pane-tmpdirs, pytest retention, BUILD_SCRATCH_ROOT, NODE_COMPILE_CACHE.
- **Relates to:** [approval authority plan](2026-12-13-approval-authority-table.md), [chat workspace plan](2026-12-13-chat-workspace.md), [deterministic cleanup](../features/deterministic-cleanup.md), [bounded leader context](../architecture/bounded-leader-context.md).

## Goal

Owner brief b-20261214-1007-59c8 authorizes building the gaps from garden audits b-20261214-0944-2548 and b-20261214-0944-d885 and scratch research b-20261214-0943-3b7d. This dispatch delivers the implementation plan. The companion plan `docs/plans/2026-12-14-garden-comms-chat.md` started with 13 units. Its evidence addendum adds `digest-order` and `tmp-pane-dirs`, and extends `docs-fixes` to cover both feature pages. This plan uses those units as prerequisites.

The poteto research is in `agent-practice-building`: `research_notes/software-factories/concrete-techniques-lauren-tan.md` and `reports/pstack-and-agent-native-factory-review-2026-12-08.md`. Its guardrail cycle belongs to the companion run. The follow-ups below address the recurring budget raises and findings that disappear from the digest.

## Architecture

The authority table owns policy and row validation. The decisions command owns enforcement before mutation. Garden reads verified grant evidence and renders findings by severity before applying display limits. Cleanup routes refused worktrees using their repository and ledger provenance. Chat and the Oversee scheduler keep separate identities. The pane module owns short temporary paths and build scratch settings, with a small call-site change in worker dispatch.

## Tech Stack

Python, TOML, pytest, Git, Herdr, and systemd user services. Use the existing Agent Ops state stores, CLI runners, and installer smoke harness.

## Global Constraints

- Use a disposable state directory, Git fixture, Herdr server or install prefix for implementation proofs. Live activation follows a passing isolated proof and the existing install workflow.
- Keep cleanup opt-in. Require the owner's dead-pane carve-out and all four checks before removing anything under it. A failed or unavailable check holds the path.
- Keep the 664-line dispatch cap in force. Dispatch-worktree is also frozen under lead decision b-20261214-0434-6659. The companion's folder-trust move keeps dispatch-worktree within its tightened 760-line cap.
- Keep production release guards, explicit merge holds and existing authority reservations in force. Record the authority mode and rejection evidence in the event log. An authorized rollback uses the previous immutable install and retains that evidence.

## Evidence and companion prerequisites

The plan is based on Agent Ops commit `85e4871` and both worktrees as inspected on December 14. Live garden had 419 omitted findings. Stale conflicts occupied 39 of 50 slots, and four failed user units were absent from the visible digest. The research measured 331,055 inodes under `/tmp/agent-ops`, including 107,500 in dead or unowned entries. Those are snapshots for test fixtures, not cleanup targets.

The Units parser resolves `depends_on` against IDs in one plan. Merge the skeleton before releasing other units. The integrator must verify the following external dependencies on the integration base before initializing this run. If both plans are initialized together, use those IDs as actual dependency edges in the combined Units table.

| Follow-up unit | External depends_on | Integration condition |
| --- | --- | --- |
| repeat-budget-raises | `garden-detectors`, `garden-escalation`, `guardrail-pass`, `outcome-metrics` | Rebase the garden entry point and tests; measure against the installed companion caps. |
| granted-briefs | `digest-order`, `conflict-window`, `garden-detectors`, `token-table-trim`, `outcome-metrics` | Preserve severity bands and the existing full-list pointer. Verify that rejected authority events remain visible. |
| cleanup-ownership | `cleanup-reasons`, `tmp-pane-dirs`; dispatch d-20261214-0921-e8bf | Add routing on top of the first refusal breakdown and guarded cleanup. Verify the companion merged its registry and nested-slot cases. |
| pytest-scratch | dispatch d-20261214-0921-e8bf | Check the landed flat-slot, Git-fixture and pytest changes first. |
| chat-live, chat-cron, garden-docs | `chat-from-brief`, `chat-layout-pin`, `sweep-exited-tabs`, `docs-fixes` | Use the shipped chat command and both companion feature pages. Test the sidebar position and the scheduler in a disposable server. |

The companion plan's first revision `1d75b83` passed under gate brief b-20261214-1013-265a. The evidence addendum h-20261214-0945-1eda landed in merge `b971892`. Use its revised limits before admitting this run. The cleanup branch landed on local master in merge `401cdd8`. It includes the guarded cleanup commit `8045bd5` and flat-slot and disposable-Git-fixture fixes in `0572edf`. Its reviewed tip `fad3014` already includes pytest retention set to `none`, pane registry checks for live bindings, and build-scratch routing for `just ci`. Gate brief b-20261214-1012-2461 records passing CI and supersedes the earlier cleanup gate failure. Standalone `just test` still calls pytest directly. The landed manifest sets the cleanup cap at 1529 and tests at 496. Verify those values and the grant receipts before ticking the follow-up. Preserve the landed test cap of 496 when the companion applies its earlier 400-line grant.

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| authority-policy | Define enforced action rows and validate the table | agent_ops.authority | - | yes | `just test plugin/tests/test_authority.py` |
| authority-sprawl | Verify the newly delegated Sprawl classes in the grant command | agent_ops.sprawl_approvals, agent_ops.decisions, tests.decision-workflow | authority-policy | no | `just test plugin/tests/test_sprawl_approvals.py plugin/tests/test_sprawl_grant.py plugin/tests/test_decision_queue.py` |
| authority-writes | Reject unauthorized decision mutations before writing | agent_ops.decisions, tests.approval-gates, tests.decision-workflow | authority-sprawl | no | `just test plugin/tests/test_approval_gates.py plugin/tests/test_decision_queue.py` |
| authority-briefs | Require the authority path for decision and blocker closure | agent_ops.divisions, tests.context_filtering | authority-writes | no | `just test plugin/tests/test_bounded_lists_and_garden_prune.py` |
| repeat-budget-raises | Report repeated module and repository budget raises | agent_ops.garden, tests.garden | - | no | `just test plugin/tests/test_garden.py` |
| granted-briefs | Hide fully granted decisions from garden and Oversee action lists | agent_ops.garden, agent_ops.divisions, agent_ops.list_views, agent_ops.sprawl_approvals, agent_ops.cli, tests.garden, tests.context_filtering | repeat-budget-raises, authority-briefs | no | `just test plugin/tests/test_garden.py plugin/tests/test_bounded_lists_and_garden_prune.py plugin/tests/test_sprawl_grant.py plugin/tests/test_cli.py` |
| cleanup-ownership | Route refused worktrees to the people who can act | agent_ops.cleanup, tests.cleanup, tests.cleanup-worktrees | - | no | `just test plugin/tests/test_cleanup.py plugin/tests/test_cleanup_worktrees.py` |
| pytest-scratch | Keep pytest retention at none and route standalone tests to build scratch | unassigned | - | no | `bash tests/pytest-scratch.bash` |
| pane-build-env | Prepare safe shared build settings and short per-pane TMPDIR | agent_ops.pane_tmp | - | no | `just test plugin/tests/test_pane_tmp.py` |
| dispatch-build-env | Pass the build settings to worktree worker launches | agent_ops.dispatch, tests.oversee-dispatch | pane-build-env | no | `just test plugin/tests/test_oversee_dispatch.py` |
| chat-live | Prove persistent subjects and the dedicated chat workspace | agent_ops.chat | - | no | `just test plugin/tests/test_chat.py` |
| chat-cron | Prove scheduler isolation with real chat identity and stale state | agent_ops.oversee, tests.oversee-dispatch | chat-live, dispatch-build-env | no | `just test plugin/tests/test_oversee.py plugin/tests/test_oversee_dispatch.py plugin/tests/test_interactive.py plugin/tests/test_chat.py` |
| garden-docs | Extend the companion garden page with the follow-up workflows | unassigned | granted-briefs, cleanup-ownership, chat-cron | no | `just docs` |

## Integrator paths

- `agent-practice-sprawl.toml`
- `plugin/config/approval-authority.toml`

## Integrator config writes

- `agent-practice-sprawl.toml`
- `plugin/config/approval-authority.toml`

## Authority rows and refusal replays

### authority-policy

Own `authority.py` and `test_authority.py`. The integrator owns the protected table. Stage the owner-backed row changes on the integration branch before this unit runs, while the existing commands still observe. Validate unique known rows and nonempty sources for enforcement. Resolve the missing source on `hook-trust-or-login` against an owner record. Keep the owner-tier defaults for open Q5, Q6 and Q8, routing unresolved cases to the owner without treating a draft default as a grant.

| Affected rows | Required evidence |
| --- | --- |
| `routine-integration`, `reversible-work`, `acknowledge-landed-work` | Verified division remit; landed, checked and revertible evidence when acknowledging landed work. |
| `sprawl-within-remit`, `sprawl-beyond-remit`, `dependency-or-check-change` | Exact repository and scope, independent expert opinion and checked grant. Apply the later rulings b-20261214-0919-81d3 and b-20261214-0922-11b5 only after code can verify their conditions. |
| `expired-monitor-cleanup` and the new dead-pane temporary-directory carve-out below `destructive-delete` | An exact run or path and current qualifying evidence. For dead panes require no open handle, cwd or mmap, no live PID naming the path or TMPDIR, no bound socket, and newest ctime at least 60 minutes old. |
| `owner-choice`, `release-tag`, `spend`, uncovered `destructive-delete` and other reserved rows | A matching owner answer or cited owner decision for the requested scope. Retain exact repo, tag and commit verification in the existing release guard. |
| Rows with `external_input` | Internal evidence and the row's existing guards. External text alone cannot establish approval. |

A delegated split requires an existing structure over 2,500 lines and no added code or dependencies. A capability declaration must match existing code. For a bounded `max_accepted` raise, every added edge entry needs an expiry of at most 90 days. Require the dependency expert to attest maintenance advantage, license and clean-room compatibility, package health, and minimal scope. Paid charges, incompatible or unvetted licenses, unreviewed digest-only weakenings, and destructive deletes outside the carve-out remain owner tier. Until the structured record supports a delegated class, keep it at owner tier and route it to the lead for the missing implementation. These authority changes do not grant any budget in this plan.

Replay invalid, unknown, duplicate and sourceless rows. Check the open rows and the reserved cases. Verify that the one matching owner answer and each already supported delegated scope can pass their own checks.

### authority-sprawl

Put the exact-scope validators and receipts in `agent_ops.sprawl_approvals`. Keep action-class authorization in the Decisions CLI, which already imports both Authority and Sprawl Approvals. Pass the checked class and verified scope into the grant writer through that boundary. Check structural changes and expiry from the proposed diff and reviewer attestations. Bind both briefs and the receipt to the exact scope and repo. Keep unsupported or unproven changes at the owner tier.

Test each accepted delegation and each rejected near match. Include a split with added code, a capability absent from code, an edge expiry beyond 90 days, a dependency with incomplete expert evidence, and an unreviewed digest-only weakening. Reuse verified grant records for the later action-list filter.

### authority-writes

Own `decision_authority.py`, `decisions_cli.py` and `decision_local.py`. Turn the existing checks for `decisions close`, `qualify` and `local` into refusal before any write. Move the local check ahead of `record_local`. Use the recorded class and scope, verify any supplied evidence ID, and bind the caller to the current division and trusted session. A caller cannot lower the class by naming an easier one or by setting environment values. Invoke the existing exact-grant checks for known Sprawl scopes.

The audit reported 14 `authority-would-refuse` events. The retained event log contains the following 14 rows, all for `close`. Use the listed IDs to fixture the refusal shapes without replaying mutations against live briefs.

| Class | Caller → required | Count | Example target |
| --- | --- | --- | --- |
| `owner-choice` | lead → owner | 5 | `b-20261214-0022-96d2` |
| `owner-choice` | worker → owner | 2 | `b-20261213-1959-3c69` |
| `routine-integration` | worker → lead | 1 | `b-20261213-2151-0942` |
| `sprawl-beyond-remit` | lead → owner | 4 | `b-20261213-2301-4c22` |
| `sprawl-within-remit` | worker → lead | 2 | `b-20261214-0350-2a2e` |

A refused command exits nonzero and logs command, target, class, caller, required tier, division and reason under `authority-refused`. Assert unchanged decision and brief files for each rejected path, including external-only evidence, stale or wrong-scope evidence and an unmatched class. Test a valid local disposition, lead close, owner close and owner-required qualification. If explicit observe-mode replay remains available, keep it limited to a disposable harness.

The release guard's repo, tag and commit checks stay active. The authority build covers the existing decision mutation paths and the grant command. It grants no release, account, host or other reserved action.

### authority-briefs

Own the CLI brief closure in `cli_divisions.py`. Allow direct resolution of routine info briefs. Send decision and blocker closures through `decisions close`, with existing trusted internal closure paths preserved. Replay an info close, a refused direct decision or blocker close, and an authorized decisions close. Confirm refusal leaves the ledger untouched.

## Garden findings and action lists

### repeat-budget-raises

Read each repo's default integration branch's `agent-practice-sprawl.toml` history through garden's Git runner. Compare positive `budget_lines` changes between first-parent snapshots over 30 days. File a finding at three increases for one module or for a repo across distinct change commits. Count a merge once and use module names as keys. Use verified grants for links or attribution when available. Skip incomplete history with an explicit diagnostic. Leave decreases, missing baselines and `max_accepted` out of the line-budget counter.

Prove two raises stay quiet, three raises flag a module or repo, and unrelated config edits and merged duplicates add no counts. Report the commit IDs and previous and current limits so the lead can review the next refactor.

### granted-briefs

Expose verified decision IDs at the Sprawl grant boundary. The garden collector passes them to its report renderer. In `cli.py`, replace the existing brief-dispatch lambda with an entry point that injects the grant lookup for `brief list --for-oversee`. Pass the result through `cli_divisions.py` to the shared filter. Both top-level consumers already import Sprawl Approvals. Require the same brief, repo and all approved scopes. A title beginning `Lead: grant` is a display hint, never approval evidence. Keep a partial grant actionable when it includes a pending or declined scope. Keep all original briefs discoverable in the historical list.

Replay full, partial, missing, expired or mismatched grants and a forged title. Assert only the fully granted entry drops from the action list and garden notification count. Preserve real blockers and scope the lookups to repos in the digest. Count both `authority-refused` and legacy `authority-would-refuse` events, with the mode visible. In the combined replay, keep failed user units ahead of the conflict window and verify the companion's omitted-findings count and full-list command.

## Cleanup ownership and scratch routing

### cleanup-ownership

Extend the companion reason summary with category, owner, and action. Resolve the repo's division through the existing cleanup and ledger context. Keep the dry-run and apply removal decisions identical to the baseline. Preserve unrecognized reasons with their raw detail and an unassigned owner.

| Refusal in audit | Count | Owner and next action |
| --- | --- | --- |
| Unmerged | 75 | Owning division lead reviews branch and integration evidence. |
| Active | 71 | Current run or dispatch owner checks whether it can finish; cleanup holds it. |
| Dirty | 18 | Existing dirty-worktree handoff goes to the repo owner. |
| No integration branch | 14 | Repo's division lead fixes or records the integration target. |
| Merge hold | 4 | Hold issuer or authorized lead reviews the recorded hold. |
| Non-worktree | 1 | Host or repo maintenance verifies the Git registration. |

Replay all six categories and an unknown repo. Confirm active, held and dirty worktrees remain protected. Preserve the existing dirty and unmerged reporting routes and avoid duplicate handoffs. The 183-refusal snapshot is a fixture, not a mandate to remove anything.

The landed guarded cleanup reads `pane-tmpdirs.json` for live bindings and recognizes flat eight-character slots. The companion's `tmp-pane-dirs` unit owns any remaining recognition gaps and replay for random registered slots and their nested `mkdtemp` children. Check its cases for live and closed bindings, recent paths and unregistered names before claiming this unit. Require the four dead-pane checks, scoped roots and opt-in behavior when integrating that work. Route any missing recognition case back through `tmp-pane-dirs`.

### pytest-scratch

Verify `tmp_path_retention_policy = "none"` after the cleanup branch lands. Add the single setting only if missing. Route standalone `just test` to a per-invocation directory below the verified `BUILD_SCRATCH_ROOT` with the same short-path exclusions as CI. Keep nested CI from allocating twice. Use `tests/pytest-scratch.bash` to replay the actual recipe in a disposable prefix with a fake pytest runner. Assert the effective retention setting, separate directories, failure exit status and cleanup, CI nesting, and fallback without a writable scratch root.

### pane-build-env

Own `pane_tmp.py` and its tests. Use configured writable fast scratch for `BUILD_SCRATCH_ROOT`. Use a user-owned shared `NODE_COMPILE_CACHE` subdirectory outside per-pane temp slots. Keep cache and scratch independent of `TMPDIR`. Use the existing host root configuration or an explicit launch environment value. Validate ownership and permissions before sharing the cache. Leave shared settings unset when host configuration or mount evidence is absent.

Keep the short pane temp root and test the longest real Herdr or agent socket suffix against Linux's 108-byte `sun_path` field, including its terminating NUL. Measure encoded bytes, including multibyte roots. Verify two worker slots share the Node cache but have different TMPDIRs. Replay long roots, missing and read-only scratch, and an unsafe cache directory.

### dispatch-build-env

Own only the call to the pane environment builder in `dispatch_context.py` and the dispatch replay. Extend the existing call for build worktrees. Keep the measured change within the existing 664 cap, with the pane module holding the policy. Use the target host's resolved configuration for offloaded launches. Never export an omarchy-main path to a host that lacks it. Check the actual Herdr launch arguments and keep investigate and review workers on the existing environment.

If this needs more room, first finish the recorded in-module redesign under `redesign:agent_ops.dispatch` and remeasure. If still over, file a measured revised request with the lead under b-20261214-0434-6659 before admitting that change. The plan requests no dispatch or dispatch-worktree cap increase.

## Owner chat and feature documentation

### chat-live

Phase 1 already writes `chat-subjects.json` and creates dedicated `chat` tabs. The audit found no live registry or workspace. Prove first invocation and reopen in a disposable Herdr instance using the installed artifact. Check one persistent row and live tab per normalized subject, a second subject, a restart with a stale pane, and reuse without disturbing the owner workspace. Fix only gaps the replay exposes. After acceptance, use the real chat command for the first owner-selected subject at live activation and inspect its row and workspace. Never seed the production registry by hand, move the existing desk conversation, or choose a topic on the owner's behalf.

### chat-cron

The companion tests cover message and wake targeting. Own the Oversee rotation and scheduled housekeeping replay here. Use real scheduler command lines with disposable state containing an Oversee pane, a division desk and bound and unbound chat panes. Include a stale chat pane and an adversarial name collision. Verify rotation, tick and tick-dispatches select by managed identity and workspace rather than by division label alone. Live chat panes receive no prompt, focus, movement, relabel or close from scheduled Oversee maintenance. Test that managed desks still receive their normal scheduled work. The companion interactive sweep may reclaim an exited, unfocused chat tab under its existing ownership checks. Verify that reclamation preserves the subject and that the chat command reopens it. Route any independently found wake or message defect to that module's unit before integration.

### garden-docs

Extend the companion's `docs/features/garden.md` with repeat budget raises, verified grant filtering and refusal ownership. Keep its severity bands, bounded and full findings walkthrough, dry-run example and timer notes. Verify the combined workflow against the integration build in isolated state. Link the companion `docs/features/chat.md`. If either page is missing, return it to `docs-fixes` before closing the combined run.

## Related scratch work for lead intake

The research lists changes outside this checkout or outside the ten follow-ups. Record these against the owning repo or host, with their own proof and measured grants before dispatch:

- Agent Quota owns depth-aware session PID matching with UID and command identity, and safe handling of unreferenced FIFOs in dead managed slots. Replay the 14 FIFO and three false PID refusals while holding the open-process and live-session cases.
- The host-config owner can review `cleanup.remove_pane_tmp=true` and `disk_scratch.max_size_gb` after the guarded code ships. Compare the live drop-in and repo config first. Standalone approval for today's paths still requires current per-path evidence.
- The tracked `clean-scratch` source owner should stop reading `uv.lock` and `Cargo.lock` as PID files and replay actual PID metadata. Measure the scan's peak memory and elapsed time under the 300-second service limit. Set a scratch size cap only after the owner of that host config measures a realistic high-water mark.
- Route pytest retention and build-scratch adoption in the other 19 repos to their owners. The non-carved `/mnt/scratch` purge and per-project retention remain owner decisions. Keep `/mnt/scratch/metrics` and active pilots protected.

## Sprawl grants before tick

Request `plan-budget:docs/plans/2026-12-14-garden-followups.md` for the ceilings below. Each changed limit is a separate `limit-weakening:module.<name>.budget_lines-><new>` scope. These are proposed ceilings, measured from the review base and estimated implementation delta. Recheck against the integration base and file a revised exact scope if the predecessor cap changes.

| Module | Measured at review base | Old limit for this run | Requested limit | Scope |
| --- | ---: | ---: | ---: | --- |
| `agent_ops.authority` | 386 | 400 | 510 | Enforced rows, validation and policy tests |
| `agent_ops.sprawl_approvals` | 963 | 980 | 1190 | Scoped delegation checks, receipt IDs and tests |
| `agent_ops.cli` | 1593 | 1593 | 1635 | Verified grant lookup for Oversee brief dispatch and CLI test |
| `agent_ops.decisions` | 1040 | 1040 | 1170 | Pre-write checks, evidence handling and grant policy boundary |
| `tests.approval-gates` | 328 | 328 | 410 | Negative CLI replays |
| `tests.decision-workflow` | 560 | 560 | 630 | Authorized and denied transitions and grant wiring |
| `agent_ops.divisions` | 1416 | 1416 | 1470 | Direct brief close and garden report plumbing |
| `agent_ops.garden` | 523 | 880 after companion grant | 1040 | Repeat raises, authority events and grant lookup |
| `tests.garden` | 261 | 660 after companion grant | 785 | History, authority event and grant fixtures |
| `agent_ops.list_views` | 809 | 915 | 915 | Actionable filtering fits |
| `tests.context_filtering` | 629 | 660 after pending companion grant | 730 | Brief refusal and grant-filter replays |
| `agent_ops.cleanup` | 1301 | 1529 on landed cleanup branch | 1605 | Refusal ownership on top of the companion summary |
| `tests.cleanup` | 379 | 496 on landed cleanup branch | 545 | Refusal owner reporting replays |
| `tests.cleanup-worktrees` | 531 | 531 | 610 | Owner routing fixtures |
| `agent_ops.pane_tmp` | 876 | 997 on cleanup branch | 1090 | Build environment and socket-path tests |
| `agent_ops.dispatch` | 662 | 664 | 664 | One existing call-site change fits |
| `agent_ops.chat` | 413 | 520 after companion grant | 600 | Registry and workspace replay |
| `agent_ops.oversee` | 1102 | 1102 | 1140 | Scheduler selection and isolation |
| `tests.oversee-dispatch` | 328 | 378 | 485 | Launch and scheduler replay |

Use existing charter paths for the workers. Shell recipes, the pytest config and docs use the integrator's normal scope rules. The plan adds zero modules, third-party dependencies or accepted edges. Pass grant evidence through the current garden and report interfaces, and reuse the existing dispatch-to-pane import. If a new edge is necessary, bring its exact endpoints and measured need back to the lead before changing the manifest. The lead and independent expert record each grant with `decisions sprawl-grant`. The integrator records the receipts in the manifest before spawning units. The authority table is protected. Freeze its exact integrator config-write path at plan approval. Retain the explicit approval required for any later change to that path list.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | ---: | ---: | ---: | --- |
| New modules or packages | 0 | 0 | 0 | Existing module boundaries own the code. |
| New external services or daemons | 0 | 0 | 0 | Existing scheduler and garden invocations run the checks. |
| New protocols or wire formats | 0 | 0 | 0 | Existing registry, grant and event records carry the data. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Use the installed commands and existing runners and stores. |
| New lines, estimated | 1600 | 1420 | 0 | Includes implementation, focused replays and the garden feature page. The module caps above govern measured changes. |

## Library search

Not needed: the existing Git and Herdr command runners, TOML reader, atomic state writes and grant verification cover the work.

Run each unit's check, then `just ci` at the combined integration revision. Verify the companion and cleanup prerequisites there again. Keep the plan's approval separate from live activation.
