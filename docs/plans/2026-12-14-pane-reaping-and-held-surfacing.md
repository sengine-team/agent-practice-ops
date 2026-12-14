---
kind: plan
status: draft
date: 2026-12-14
last_verified: 2026-12-14
level: I1
---

# Unblock finished worker pane reaping and surface lead-held panes

Unblock safe finished worker panes held by archived completion briefs, resolved read-only briefs or handoffs, deleted worktrees, and clean zero-commit active dispatches, while preserving live-process and uncommitted-work safety and surfacing remaining lead-held panes to division leads and `agent-ops garden`.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Level:** I1
- **Last verified:** 2026-12-14
- **Read when:** carrying out handoffs h-20261214-1050-b9fa, h-20261214-1054-aced, or part 2 of h-20261214-1055-505d, fixing stuck done/idle worker pane reaping, surfacing held panes to division leads and garden, auditing `agent-ops-reap-panes.service`, or granting this plan's Sprawl budgets.
- **Search terms:** pane reaping, agent-ops clean, missing completion receipt, archived briefs, active dispatch, deleted worktree, zero-commit build, lead-held panes, clean-held-panes, agent-ops-reap-panes, h-20261214-1050-b9fa, h-20261214-1054-aced, h-20261214-1055-505d, h-20261214-0908-37f1.
- **Relates to:** [receipt-based clean](../features/receipt-based-clean.md), [deterministic cleanup](../features/deterministic-cleanup.md), [garden comms and chat plan](2026-12-14-garden-comms-chat.md), and [garden follow-ups plan](2026-12-14-garden-followups.md).

## Goal

At 2026-12-14 05:49 EST, the owner noticed finished worker panes accumulating across workspaces (handoffs `h-20261214-1050-b9fa`, `h-20261214-1054-aced`, and part 2 of `h-20261214-1055-505d`; brief `b-20261214-1050-6e83`). A dry run of `agent-ops clean --include-done --include-idle` and the 05:51 EST `agent-ops-reap-panes.service` run closed zero of 62–63 done/idle worker panes. Independent read-only audit `b-20261214-1101-1b74` (`ao-reap-panes-why-fb62`) converged on the same code lines and live process evidence.

Because `agent_ops.clean` has 2 lines of Sprawl headroom (`1389 / 1391`), `tests.clean` has 19 (`1331 / 1350`), `agent_ops.garden` has 7 (`523 / 530`), and `tests.garden` has 0 (`261 / 261`), this dispatch delivers the evidence-backed implementation plan and `agent-ops-reap-panes.service` audit first. No product code is changed in this commit.

## Architecture

Keep every change inside existing modules with zero new modules, zero new import edges, and zero new third-party dependencies:

- `agent_ops.clean` owns pane unblocking, live-process and uncommitted-work guards, stale-merged verification, atomic persistence of held-pane snapshots (`<state_dir>/clean-held-panes.json`), and deduplicated division-lead summary briefs for panes held past grace. It reads archived briefs through `briefs.list_briefs(..., include_resolved=True, include_archived=True)` and completed handoffs through `divisions.read_json_list` / `divisions.read_json_lines`, both already inside its `agent_ops.divisions` import boundary.
- `agent_ops.garden` reads `<state_dir>/clean-held-panes.json` through `divisions.read_json_list` in `garden_host.py`, surfacing held panes past grace in system findings and per-division digests without importing `agent_ops.clean`.
- `agent_ops.dispatch_worktree` stays untouched in this plan, preserving its frozen 760-line cap (lead decision `b-20261214-0434-6659`) and coordinating with the `h-20261214-0908-37f1` redesign.

## Tech Stack

Python, Git, Herdr, systemd user units, pytest, Agent Practice Docs, and Agent Practice Sprawl.

## Global Constraints

- Never close a pane with uncommitted work in its local worktree or with a live non-MCP child process or active background task.
- Always run live-process checks before deleted-worktree or merged-status shortcuts.
- Never trust a `dispatch-worktrees.json` record's `status == "merged"` when the local worktree still exists unless Git confirms the worktree is clean and the branch is an ancestor of the repository's integration branch (`HEAD` / configured target).
- Keep `--force` behavior restricted to explicit operator override while continuing to protect `working`, focused, interactive `int:*`, and standing `oversee` / `<short>:ovr` panes.
- Do not modify `agent_ops.dispatch_worktree` or `agent_ops.divisions` in this run.
- Keep `clean-held-panes.json` an internal Agent Ops state file owned by `clean` and read by `garden` (not an external wire format).

## Live evidence and reap-panes audit

Measured on `omarchy-main` on 2026-12-14 at 05:51 EST (installed snapshot `401cdd8`, repo `master` `5af49f0`). The 05:51:21 `agent-ops-reap-panes.service` run logged `closed 0 pane(s), skipped 63 pane(s)`.

### Breakdown of all 63 skipped panes

| Skip reason | Count | Verified root cause |
| --- | ---: | --- |
| `missing completion receipt` | 32 | 31 local + 1 remote (`l-legion/wP:p1`). Of the 31 local panes: **27** filed a manual brief that the lead resolved and `garden_prune` archived into `archive/briefs/*.jsonl` (19 `info`/`blocker` and 8 `decision` on `investigate`/`garden`), invisible because `dispatch_worktree_store.worker_reports()` omits `include_archived=True`; **3** (`wVD:p1`, `wVW:p8`, `wVW:pC`, all `investigate`) have an **open** `decision` brief misclassified because `_COMPLETION_SEVERITIES` excludes `decision`; **1** (`wW1:p1`, dirty) had only an auto-stop notice and resumed working; **1** (`wTQ:p92`, dirty) had only archived auto-stop notices and must stay held. |
| `active dispatch` | 9 | **2** have already-deleted worktrees (`wVG:p1` `d-20261214-0532-ff49`, branch gone; `wTY:p2Z` `d-20261214-0912-36c9`, 0 commits ahead): `_receipt_held` returns `False` at `clean_sweep.py:140`, then `_held` falls through to `if record and record.status == "active"` at `clean_sweep.py:173` (which also overrides the 24-hour `WAIT_EXPIRY` on active build worktrees). **7** (`wTQ:p9B`, `wTQ:p9M`, `wTQ:pA0`, `wTQ:pAK`, `wTQ:pAP`, `wTY:p2W`, `wTY:p3M`) are caught in a **3-way deadlock** on clean zero-commit (`ahead=0`) build worktrees: `dispatch_worktree_merge._readiness_check` (`dispatch_worktree_merge.py:74-78`) returns `"pending"` (`no commits ahead`) without closing `status="active"`, `clean_sweep._held` (`clean_sweep.py:173`) refuses to close the pane because `status=="active"`, and `cleanup_worktrees` refuses to reap the worktree because the pane is live (`cleanup_live.py:137-155`). |
| `waiting on lead: open brief` | 6 | Open `blocker` or `decision` briefs (`wVJ:p1`, `wTQ:p7B`, `wTQ:p7J`, `wTQ:p8T`, `wTQ:p80`, `wTQ:pAS`). On `wTQ:p7B` and `wTQ:p7J`, lead-authored `decision` grants filed with `--run <did>` stayed open even after newer manual `superseded:` `info` briefs were filed; `clean_receipt.waiting_briefs()` (`clean_receipt.py:51-57`) still holds on the older open brief. All 6 stay silent until the 24h expiry (which `clean_sweep.py:173` overrides for active build worktrees) with no lead reminder or garden entry. |
| `live background task or child process` | 6 | 4 local + 2 remote (`l-legion/wS:p1`, `l-legion/wS:p2`). `clean_sweep._held()` (`clean_sweep.py:168-170`) runs `pane_shows_background_work()` before `has_deleted_worktree()`. Verified via `ps --ppid`: deleted-worktree pane `wV7:pR` (`33f0`, Claude PID `3966672`) genuinely has live detached bash child PID `2054840` running a 9.8-hour self-matching `while pgrep -f ...` loop, and `wVC:p5` (Claude PID `1438445`) has live detached bash child PID `1408875` running a 4.6-hour `until ! pgrep -f ...` loop (`pane_has_live_children` missed both because detached background shells sit outside `foreground_processes`). `pane_shows_background_work` rightly protected both; they must stay open while those processes live, and surface to their division leads as long-held panes. |
| `live run worktree` | 6 | Unit panes (`wTY:p38`, `p3A`, `p3B`, `p3E`, `p3Q`, `p3S`) in active `status="running"` run `r-20261214-0533-f7fc`. Rightly protected while the run is live. |
| `waiting on merge` | 4 | Briefed dispatches with unmerged branch commits (`wTQ:pAB`, `wTQ:pAZ`, `wTY:p3T`, `wVP:p1`). Rightly held until merged, held with `never merge`, or past 24h expiry. |

### Secondary safety gaps found in code audit

1. **Live-child check skipped on deleted worktrees and `status == "merged"`:** `clean_sweep.py:140` returns `False` for deleted worktrees and `clean_hold.py:101` returns `("", None)` for `record.status == "merged"` or missing worktree before `clean_receipt.pane_has_live_children` runs. A pane with a live non-MCP child process and no background footer could close prematurely.
2. **Stale `"merged"` record bypasses unmerged-branch check:** `clean_hold.py:101` trusts `record.status == "merged"` without checking whether the local worktree still exists with uncommitted edits or unmerged commits (the exact hazard highlighted by `d-20261214-0940-76ea` and `h-20261214-0908-37f1`).
3. **Linux ` (deleted)` cwd suffix:** Herdr reports deleted worktree paths with a trailing ` (deleted)` (for example `.../dispatch-d-20261214-0532-ff49 (deleted)`), which prevents `_WT_DID_RE` (`clean_receipt.py:36`) from extracting a dispatch ID when launch records are absent.
4. **Dirty-pane closing policy conflict:** `docs/features/receipt-based-clean.md` item 3 and `plugin/tests/test_clean_hold.py:102-126` currently close briefed dirty or `status="merged"` dirty panes after filing a `dirty_report` handoff. To uphold the owner invariant ("Never close a pane with uncommitted work or a live process"), `clean-unblock-finished` must keep local dirty panes open (still filing/reusing the deduped `dirty_report` handoff when past grace) unless `--force` is passed.

### Audit of `agent-ops-reap-panes.service`

- **Source and location:** `/home/ntw/.config/systemd/user/agent-ops-reap-panes.{service,timer}` was installed on 2026-12-12 from `/mnt/work/projects/machine-configuration-omarchy-main/systemd/user/agent-ops-reap-panes.{service,timer}`. **No `agent-ops-reap-panes.*` unit file exists in `agent-practice-ops/plugin/systemd/`** (this repo ships `agent-ops-tick.service`, which already runs `agent-ops clean --include-done` every 2 minutes, and `agent-ops-cleanup.service`, which runs `agent-ops clean --apply --keep-done` daily).
- **Why plain `agent-ops clean` without `--apply` / `--include-done` / `--include-idle` is NOT the blocker:**
  - `dry_run` defaults `False` (`clean_cli.py:39`, `clean_sweep.py:37`), so plain `agent-ops clean` closes eligible panes live.
  - `--include-done` defaults `True` (`clean_cli.py:34`, `clean_sweep.py:33`), so `done`, `exited`, and `stopped` panes are checked immediately and `idle` panes are checked automatically after `--idle-grace` (`10m`, `clean_sweep.py:215`). Passing `--include-idle` would only bypass the 10-minute grace on freshly idle panes.
  - Worktree reaping (`apply_worktrees=not cfg.dry_run`, `clean.py:253`) already runs without `--apply`; `--apply` only gates deletion of aged state files, dead-PID tmpdirs, and aged host sessions (`cleanup.py:88-96,204-223`), which belongs on the daily `agent-ops-cleanup.timer`, not a 5-minute pane reaper.
- **Overlap and cost:** Because `clean.run_clean` unconditionally runs `cleanup.run_cleanup(apply=False, apply_worktrees=True)`, each 5-minute run duplicates `agent-ops-tick.service` (every 2m), scans all 196 worktrees across every repo (`~8.7s` CPU / `~12.8s` wall clock, `291M` peak RSS), and writes all 62–63 `skipped` lines only to `journalctl`, where neither leads nor garden see them.
- **Cross-repo follow-up (separate from this plan):** After this plan lands and is installed live, `sys:ovr` can decide in `machine-configuration-omarchy-main` whether to retire `agent-ops-reap-panes.timer` (relying on `agent-ops-tick.service` every 2m) or keep it as an independent fallback once pane reaping works.

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| clean-unblock-finished | Unblock safe finished panes and enforce live-process and dirty guards | agent_ops.clean, tests.clean | - | yes | `just test plugin/tests/test_clean_receipt.py plugin/tests/test_clean_hold.py plugin/tests/test_clean.py` |
| clean-surface-held-panes | Persist held finished panes and surface aged holds to division leads | agent_ops.clean, tests.clean | clean-unblock-finished | no | `just test plugin/tests/test_clean_hold.py plugin/tests/test_clean_receipt.py plugin/tests/test_clean.py` |
| garden-held-panes | Surface held finished panes in garden system and division digests | agent_ops.garden, tests.garden | clean-surface-held-panes | no | `just test plugin/tests/test_garden.py` |
| reap-panes-docs | Update clean feature docs for unblocking, safety guards, and surfacing | unassigned | clean-surface-held-panes, garden-held-panes | no | `just docs` |

## Integrator paths

- `agent-practice-sprawl.toml`

## Integrator config writes

- `agent-practice-sprawl.toml`

## Work and acceptance checks by unit

### clean-unblock-finished

Own `clean_receipt.py`, `clean_hold.py`, `clean_sweep.py`, `clean_idle.py`, `clean_idle_store.py`, `clean_wait.py`, and `plugin/tests/test_clean_receipt.py`, `plugin/tests/test_clean_hold.py`, `plugin/tests/test_clean.py`.

1. **Live-process check first:** Check both `clean_hold.pane_shows_background_work(sweep.herdr, pid)` and `clean_receipt.pane_has_live_children(sweep.herdr, pid)` in `_held` before any deleted-worktree or `status == "merged"` shortcut. Never close a pane with a live non-MCP child or active background footer (even when its worktree is deleted, as in `wV7:pR`).
2. **Uncommitted-work and stale-merged guards:** Never close a local pane whose existing worktree is dirty (`worktree_is_dirty`), unless `--force` is passed. When `record.status == "merged"` and `Path(record.worktree).is_dir()` is still true, verify the worktree is clean and `git merge-base --is-ancestor refs/heads/<branch> HEAD` exits 0 (or branch is absent) before allowing closure, protecting against stale `merged` records whose branch is still unmerged (`d-20261214-0940-76ea`). Update `test_clean_hold.py` where legacy tests closed dirty non-forced panes.
3. **Archived completion receipts:** In `clean_receipt.completion_brief_run_ids(state_dir)`, read `briefs.list_briefs(None, include_resolved=True, include_archived=True, state_dir=state_dir)` filtered by `brief.is_worker_result` and excluding `dispatch_worktree.INTEGRATION_BLOCKER_PREFIX` titles, so archived resolved briefs keep counting as completion receipts while archived auto-stop notices still do not.
4. **Read-only / `investigate` / `garden` / `review` completion rules:**
   - Load dispatch launch `mode` (and `division`) from `dispatches/<did>.json` into `IdleContext`.
   - When a dispatch has an open `decision` brief (`did in hold.waiting`), classify it as `waiting on lead: open brief <id>` rather than `missing completion receipt`.
   - For non-build dispatches (`mode in {"investigate", "garden", "review"}` with no build worktree record), count a resolved/archived manual `decision` brief or a completed handoff ID referenced in `prompts/dispatch-<did>.md` (found with `done != None` in `handoffs/*.json`, `handoffs/inbox/*.json`, or `archive/handoffs/*.jsonl` via `divisions.read_json_list` / `read_json_lines`) as a valid completion receipt when no open brief remains.
5. **Unblock stale `active` dispatch records and superseded open briefs:**
   - Strip a trailing ` (deleted)` suffix before extracting worktree dispatch IDs in `clean_receipt.py` and `clean_idle.py`.
   - In `clean_receipt.waiting_briefs()`, ignore an open `decision` brief when a newer manual `info` brief for the same dispatch has a `superseded:` title (fixing `wTQ:p7B` and `wTQ:p7J` where unresolved lead grants held superseded workers).
   - In `clean_sweep._held`, skip the `active dispatch` hold when (a) the local worktree is already deleted (`has_deleted_worktree`, fixing `wVG:p1` and `wTY:p2Z`), (b) the wait already expired past `WAIT_EXPIRY` (`24h`) with a clean worktree (fixing the `clean_sweep.py:173` override of `WAIT_EXPIRY`), or (c) the dispatch has a valid completion receipt, no open waiting brief, a clean worktree, and zero unmerged commits ahead of `HEAD` (`git merge-base --is-ancestor` exits 0 or branch ref is absent, breaking the 3-way deadlock on zero-commit `gate: pass` / resolved `gate: fail` build dispatches). Keep holding active build dispatches that are unbriefed, dirty, or have unmerged commits.

Test every path in real temporary Git worktrees: deleted worktree with stale `active` record (closes when idle, holds if live child/footer), stale `merged` record with unmerged branch or dirty tree (holds), archived `info`/`blocker` brief (closes), archived `decision` brief on `investigate`/`garden` (closes) vs open `decision` brief (holds as `waiting on lead`), completed handoff on `investigate` (closes), archived auto-stop notice only (still holds as `missing completion receipt`), and clean zero-commit briefed `active` build dispatch (closes) vs unmerged-commit `active` build dispatch (holds).

### clean-surface-held-panes

Own `clean.py`, `clean_hold.py`, `clean_sweep.py`, `clean_wait.py`, `clean_idle_store.py`, and `plugin/tests/test_clean_hold.py`, `plugin/tests/test_clean_receipt.py`.

1. **Snapshot held panes:** Track metadata for every held pane in `HoldTally` (`pane_id`, `division`, `dispatch_id`, `reason`, `since`, `agent`, `mode`, `worktree`). Resolve `division` from `record.division`, then launch `division`, then worker workspace label `<short>:ao` via `divisions.load_divisions()`, falling back to `oversee`. On non-dry-run sweeps, atomically write `<state_dir>/clean-held-panes.json` via `divisions.file_lock` + `divisions.write_json_list`.
2. **Surface aged lead-held panes to division leads:** Define `HOLD_SURFACE_GRACE = "2h"` in `clean_wait.py`. For panes held past `2h` on actionable reasons (`waiting on lead: ...`, `missing completion receipt`, `waiting on merge: ...`, or `live background task or child process`), group by division and file one deduplicated `info` brief (`reuse_open=True`, title `clean: held finished worker panes (<division>)`) summarizing counts and listing each pane, dispatch ID, reason, and age. When a division drops to zero aged held panes, resolve any open `clean: held finished worker panes (<division>)` brief. On `--dry-run`, emit `would surface N held pane(s) to <division>` and write nothing.

Test snapshot write/clear, division resolution fallback, 2-hour grace boundary, deduplication across sweeps, auto-resolution when cleared, and dry-run read-only behavior.

### garden-held-panes

Own `garden_host.py`, `garden.py`, and `plugin/tests/test_garden.py`.

1. Add `scan_held_panes(state_dir: Path, now: float) -> list[tuple[str, str]]` in `garden_host.py` reading `<state_dir>/clean-held-panes.json` via `divisions.read_json_list`.
2. Emit one finding per division with panes held past `2h` (`clean: <division> has N held finished pane(s) past 2h (...)`) into both `_host_findings` (system findings) and `by_div[division]` (per-division garden digest). Return nothing when the file is missing, empty, or all entries are within the 2-hour grace.

Test populated snapshot (grouped by division and reason), within-grace suppression, and missing or corrupt snapshot handling without crashing.

### reap-panes-docs

Own `docs/features/receipt-based-clean.md` and `docs/features/deterministic-cleanup.md`.

Document archived-brief receipts, resolved `decision`/handoff receipts for read-only/garden/investigate workers, deleted-worktree and zero-commit-briefed unblocking, stale-`merged` ancestry and dirty-worktree guards, `clean-held-panes.json` lead/garden surfacing, and the `agent-ops-reap-panes.service` audit note. Run `agent-practice-docs reindex` and `just docs`.

## Coordination with h-20261214-0908-37f1 and companion plans

- **Stale dispatch-record work (`h-20261214-0908-37f1`, `d-20261214-0940-76ea`):**
  - This plan makes zero edits to `agent_ops.dispatch_worktree`, respecting its frozen 760-line cap under `b-20261214-0434-6659` and leaving its 14 free lines for `conflict-window` in `docs/plans/2026-12-14-garden-comms-chat.md`.
  - `clean-unblock-finished` defends against both stale-record directions without waiting for `h-20261214-0908-37f1`'s dry-run reconcile command: deleted/zero-commit stale `active` records no longer hold finished panes forever, and stale `merged` records whose local worktree still has uncommitted edits or unmerged commits are verified against Git before closing.
  - Inside the `h-20261214-0908-37f1` `dispatch_worktree` redesign (due 2027-01-13), two small follow-ups complement this plan: (1) pass `include_archived=True` in `dispatch_worktree_store.worker_reports()` so `gate_readiness` also survives `garden_prune` archiving, and (2) transition clean zero-commit briefed build records out of `active` so `dispatch-worktrees.json` stops accumulating stale `active` entries for push-only and audit dispatches.
- **Companion garden plans (`docs/plans/2026-12-14-garden-comms-chat.md` and `docs/plans/2026-12-14-garden-followups.md`):**
  - Units `clean-unblock-finished` and `clean-surface-held-panes` touch only `agent_ops.clean` and `tests.clean`, which neither companion plan modifies; they can execute immediately after grant approval.
  - Unit `garden-held-panes` touches `agent_ops.garden` and `tests.garden`. Rebase its branch after whichever companion garden plan lands first, and request its incremental cap (+35 source / +50 test lines) against the landed integration cap.

## Sprawl measurements and grants before tick

Measured with `agent-practice-sprawl measure --json` at commit `5af49f0` (`master`).

| Module | Measured at `5af49f0` | Current cap | Headroom | Planned delta | Requested cap (vs `5af49f0`) | Scope |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `agent_ops.clean` | 1389 | 1391 | 2 | +95 | 1495 | Unblocking rules, live-proc/dirty/stale-merged guards, held-pane snapshot & lead surfacing |
| `tests.clean` | 1331 | 1350 | 19 | +150 | 1500 | Real-Git and fake-Herdr replays for unblocking, safety guards, and lead surfacing |
| `agent_ops.garden` | 523 | 530 | 7 | +35 | 565 (915 after `garden-comms-chat`, 1075 after `garden-followups`) | `scan_held_panes` reader and digest wiring |
| `tests.garden` | 261 | 261 | 0 | +50 | 315 (710 after `garden-comms-chat`, 835 after `garden-followups`) | Held-pane garden digest regression tests |
| `agent_ops.dispatch_worktree` | 746 | 760 | 14 | 0 | 760 (no raise) | Untouched; frozen cap preserved |
| `tests.dispatch_worktree` | 576 | 577 | 1 | 0 | 577 (no raise) | Untouched |
| `agent_ops.divisions` | 1416 | 1416 | 0 | 0 | 1416 (no raise) | Untouched |

Before ticking this plan, request under division-lead + independent-expert remit (`sprawl-within-remit`):

- `plan-budget:docs/plans/2026-12-14-pane-reaping-and-held-surfacing.md`
- `limit-weakening:module.agent_ops.clean.budget_lines->1495`
- `limit-weakening:module.tests.clean.budget_lines->1500`
- `limit-weakening:module.agent_ops.garden.budget_lines->565` (or +35 over the landed companion cap at tick time)
- `limit-weakening:module.tests.garden.budget_lines->315` (or +50 over the landed companion cap at tick time)

No new modules, no new import edges, and no third-party dependencies are requested.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | ---: | ---: | ---: | --- |
| New modules or packages | 0 | 0 | 0 | Existing `agent_ops.clean` and `agent_ops.garden` charters own this work. |
| New external services or daemons | 0 | 0 | 0 | Existing `agent-ops-tick`, `agent-ops-reap-panes`, and `agent-garden` timers run it. |
| New protocols or wire formats | 0 | 0 | 0 | Internal `clean-held-panes.json` stays within Agent Ops. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Reuses existing `briefs`, `divisions`, Git, and Herdr runners. |
| New lines, estimated | 350 | 330 | 0 | Source and test lines across `clean` and `garden`; module caps above govern measured limits. |

## Library search

not needed: the work reuses existing Agent Ops `briefs`, `divisions`, `clean`, `garden`, Git, and Herdr runners with standard-library JSON and pathlib.
