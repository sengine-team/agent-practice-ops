---
kind: plan
status: draft
created: 2026-12-18
last_verified: 2026-12-18
---

# Show what is being built and what waits on the owner

Add two panels to the top of the Agent Ops dashboard overview: **Now building** and **Waiting on you**. Both are read-only projections over sources the snapshot already samples, plus one new optional `goal` field on dispatch worktree records. This plan answers owner feedback in handoff `h-20261218-1802-9adf`; implementation is a separate dispatch.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** building or changing the dashboard overview, the Now building panel, or the Waiting on you panel.
- **Search terms:** dashboard overview, now building, waiting on you, owner-required, dispatch goal, at a glance.

## What the overview shows today

The overview gives counts, not content. `DashboardSnapshot._overview` in `plugin/scripts/agent_ops/dashboard_snapshot.py` returns `counts` per view, `active_decision_id` and `usage_24h`. The browser renders that as one "Active decision" button and a field list (`plugin/dashboard_web/dashboard_render.js`, `renderList`, `section === "overview"`). The TUI shows the same data through `plugin/scripts/agent_ops/dashboard_tui_data.py` and `dashboard_tui_poll.py`. The owner has to open the Work and Decisions views to learn what is running and what needs them.

The data for both panels is already collected by `collect` in `plugin/scripts/agent_ops/dashboard_snapshot_live.py`:

| Source | Loader | Fields today | Gap |
| --- | --- | --- | --- |
| `runs` | `division_status_collect.dashboard_runs` | `id`, `label` from run `title` or `goal`, `division`, `repo`, `state`. Live states are `running`, `paused`, `wrapping-up`, `draining`; finished runs stay for 24 hours. | None for runs. |
| `herdr` | `division_status_herdr.dashboard_herdr` | `workers`: `id`, `label`, `division`, `run_id`, `state`. | A worker label is a pane name, not a goal. |
| dispatches | not sampled | `DispatchWorktree` in `dispatch_worktree_store.py`: `dispatch_id`, `division`, `repo`, `branch`, `agent`, `created_at`, `status`. | No goal text. The task lives only in the prompt file under `prompts/`. |
| `decisions` | `_decisions`, through `decision_dashboard.snapshot_now` | Tiered rows with `tier`, `title`, `question`, `kind`, `division`, `repo`, `age`, `stale`, `owner_initiated`, `active`. | None. |
| `holds` | `_holds`, from `merge_holds.load_holds` | `id`, `target_id`, `reason`, `authority` (`owner` or `lead`), `state`. | None. |

## Now building

One row per active unit of work, grouped by division. Each row shows the project (repo name), a human-readable goal, a status and the age.

1. **Record the goal at launch.** Add `goal: str = ""` to `DispatchWorktree` and pass it from `dispatch_worktree.prepare_build_worktree` (the `DispatchWorktree(...)` call near line 111). The dispatch CLI already has the task text; store its first sentence, capped at 120 characters, with handoff IDs kept. `_decode` must accept old records without the field. Offloaded dispatches use the same record, so they get the goal too.
2. **Sample active dispatches.** Add a `dispatches` view under a new snapshot source `dispatches`, loaded from `dispatch_worktree_store.load_worktrees` and filtered to `status == "active"`. Row fields: `id`, `label` (the goal, falling back to the dispatch ID), `division`, `repo` (name only), `state`, `created_at`. Register it in `SOURCE` and `FIELDS` in `dashboard_snapshot_rows.py`.
3. **Derive the status.** Use the Herdr worker state when a worker's `run_id` or label matches the dispatch ID: `working`, `idle` or `blocked`. If the dispatch has an open `decision` or `blocker` brief, show `waiting on lead`. Otherwise show `launched`. Keep this logic in the snapshot projection, not in the browser.
4. **Merge runs and dispatches in `_overview`.** Add `now_building`: runs in a live state plus active dispatches, sorted by division, then age. Exclude finished runs inside the 24-hour window; they belong to the Work view. Cap the panel at 12 rows and report `now_building_total` so the client can say "12 of 19".

## Waiting on you

The panel lists only items that need the owner. Everything else stays in the Decisions view.

1. **Include** decision rows with `tier == "owner-required"` and `stale` false. That tier already applies the qualification rules in `decision_dashboard_signals.py`: an `owner-choice` basis or an `owner-required` gate disposition. Include open holds with `authority == "owner"`, labelled as owner reviews, because only the owner can release them.
2. **Exclude** `oversee-qualification`, `division-review` and `unrouted/stale` rows, lead holds and released holds. Do not add a second qualification rule here; if a row is wrongly tiered, fix the tiering in `decision_dashboard_signals.py`.
3. **Add `waiting_on_you` to `_overview`.** Each row: `id`, `kind` (`decision` or `hold`), `question` or hold `reason`, `division`, `repo`, `age`, `owner_initiated`. Order by `active` first, then oldest. Report the full count; show every row, since this list should be short.
4. **Link each row** to its existing detail: `decisions/<id>` or `holds/<id>`. The panel adds no write action. Answering stays in the Decisions view and its existing action routes.

## Rendering

- **Browser.** In `renderList`, when `section === "overview"`, render two `h2` sections before the counts: "Now building" with a division subheading per group, and "Waiting on you". Each row is a button that opens the detail, as other lists do. An empty panel says "Nothing building" or "Nothing needs you". When the `runs`, `dispatches`, `decisions` or `holds` source is not ready, say the panel is stale and name the source, using the envelope's `sources` status.
- **TUI.** Extend the overview route in `dashboard_tui_data.py` and its renderer in `dashboard_tui_render.py` with the same two lists, keeping existing arrow and Enter navigation.
- **API.** Both fields join the existing `overview` payload of API v1. They are additions, so v1 clients keep working.

## Files to change

| File | Change |
| --- | --- |
| `plugin/scripts/agent_ops/dispatch_worktree_store.py` | `goal` field and tolerant decode. |
| `plugin/scripts/agent_ops/dispatch_worktree.py` | Pass the goal at creation. |
| Dispatch CLI caller of `prepare_build_worktree` | Supply the task's first sentence. |
| `plugin/scripts/agent_ops/dashboard_snapshot_rows.py` | `dispatches` in `SOURCE` and `FIELDS`. |
| `plugin/scripts/agent_ops/dashboard_snapshot_live.py` | `dispatches` loader in `collect`. |
| `plugin/scripts/agent_ops/dashboard_snapshot.py` | `now_building`, `waiting_on_you` and totals in `_overview`. |
| `plugin/dashboard_web/dashboard_render.js`, `dashboard.css` | Two panels. |
| `plugin/scripts/agent_ops/dashboard_tui_data.py`, `dashboard_tui_render.py` | Two panels. |

If `dashboard_snapshot.py` grows past its complexity limit, move the two projections into a new `dashboard_snapshot_glance.py`. That path already matches the `agent_ops.dashboard_snapshot` Sprawl glob.

## Tests

- `plugin/tests/test_dashboard_snapshot.py`: next to `test_overview_uses_one_clock_and_keeps_unknown_counts`, add cases that `now_building` lists live runs and active dispatches, drops finished runs and merged dispatches, groups by division, caps at 12 with a total, and falls back to the dispatch ID without a goal. Add cases that `waiting_on_you` holds only `owner-required` non-stale decisions and open owner holds, and excludes every other tier and lead holds. Add a case that a failed source marks the panel stale rather than empty.
- Dispatch worktree store tests: an old record without `goal` decodes; a new one round-trips.
- `plugin/tests/test_dashboard_http.py`: the overview payload carries both fields under API v1.
- `plugin/tests/test_dashboard_tui.py`: the overview renders both panels and Enter opens a row's detail.
- Browser: extend the existing dashboard web fixture under `plugin/tests/dashboard_fixtures` with both panels and their empty and stale states.

## Sprawl scopes and budgets

| Sprawl module | Paths touched | State on 2026-12-18 | Expected growth |
| --- | --- | --- | --- |
| `agent_ops.dashboard_snapshot` | `dashboard_snapshot*.py` | Under its 420 budget. | About 70 lines. |
| `agent_ops.dashboard_web` | `plugin/dashboard_web/*` | Under its 569 budget. | About 40 lines. |
| `agent_ops.dashboard_tui` | `dashboard_tui*.py` | Under its 691 budget. | About 35 lines. |
| `tests.dashboard_reads` | dashboard snapshot, HTTP and TUI tests | Already over: 889 of 637. | About 120 lines. |
| `agent_ops.dispatch_worktree` | store and creation | Already over: 1011 of 980. | About 10 lines. |
| `tests.dispatch_worktree` | store tests | Already over: 796 of 768. | About 20 lines. |

`just ci` on this branch fails on 39 module budgets that predate this plan, including the three marked over above. The build cannot pass the gate until the lead grants or raises those budgets, so it needs scoped grants for `tests.dashboard_reads`, `agent_ops.dispatch_worktree` and `tests.dispatch_worktree` before it starts.

The snapshot module now imports `dispatch_worktree_store`; add `agent_ops.dispatch_worktree` to the `may_import` list of `agent_ops.dashboard_snapshot`. Measure each module with Sprawl before the build. If a budget would be exceeded, the build worker asks the lead for a scoped grant before raising it.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 0 to 1 | 0 | Only if the snapshot file needs splitting. |
| New external services or daemons | 0 | 0 | 0 | Reuses the dashboard collector. |
| New protocols or wire formats | 0 | 0 | 0 | Two additive fields in API v1 overview. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Plain projections. |
| New lines, estimated | 300 | 295 | 0 | About 155 production and 140 test lines across the modules above. |

## Library search

not needed: both panels project rows the dashboard snapshot already samples from Agent Ops' own stores. No charting or UI library is involved.

## Rollout and revert

The build lands as one commit set on a dispatch branch and passes `just ci`. Old dispatch records show their dispatch ID until they finish; no migration is needed. Reverting the commits removes both panels and leaves the `goal` field unread in stored records, which is harmless.
