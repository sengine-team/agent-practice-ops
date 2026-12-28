---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-28
actors: [human, llm]
surfaces: [cli]
---

# Keep standing-leader lists and garden digests bounded

Show General Staff and division leaders the current actionable records, then archive aged noise during `agent-ops
garden`.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-28
- **Read when:** reading `brief list`, `decisions list`, `handoff list`, `events`, or `garden/latest.md`, or checking
  what garden upkeep archived.
- **Search terms:** brief list, for-oversee, garden prune, retention-days, dry-run, events, handoff carry.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.filter-leader-lists` | List briefs, decisions, handoffs, and events with default filters and caps. | human, llm | cli |
| `feat.garden-upkeep` | Archive aged briefs, decisions, and handoffs during a garden pass. | human, llm | cli |

## How to get to it

From a leader desk, run `agent-ops brief list`, `agent-ops decisions list`, `agent-ops handoff list`, or `agent-ops
events`. Run `agent-ops garden` to refresh `garden/latest.md` and prune aged records. Pass `--dry-run` to preview
upkeep.

## Driving it

1. Run `agent-ops brief list` with no extra flags. Expect actionable open briefs, omitted heartbeats and routine info
   when no division filter is set, collapsed duplicates, and a 25-item cap.
2. Pass `--for-oversee` for the General Staff view, or `--all` to include resolved, heartbeat, info, and duplicate
   briefs.
3. Run `agent-ops decisions list` and `agent-ops handoff list`. Expect open or active records, 140-character previews,
   and a footer when items were omitted.
4. Run `agent-ops events`. Expect a 24-hour compact view with routine kinds omitted unless `--all` is set.
5. Run `agent-ops garden --dry-run`, then `agent-ops garden`. Expect an upkeep line in the digest, archived JSONL under
   the state `archive/` folder after a real pass, and at most 25 actionable briefs per division in `garden/latest.md`,
   blockers first, then decisions. Briefs resolved inside the window appear under `## Closed in this window`, apart from
   open work. `## Repair and turn coverage` leaves out subjects with no recorded turns and counts them in one line.
   Bounded state, tmp, and worktree cleanup stays in preview unless `--apply` is passed. See [Preview and apply bounded
   Agent Ops cleanup](deterministic-cleanup.md).

## Gotchas

`--all` lifts filters and the default cap. A division environment variable scopes unscoped brief, decision, and handoff
lists unless `--all` is set. `--for-oversee` is a `brief list` flag. `agent-ops events` is not division-scoped. Standing
handoffs stay open through garden upkeep. `--retention-days` must be zero or greater.

A new `Ready-work check` brief resolves the older open ready-work briefs in its division and merges them into the new
one. The garden digest shows only the newest ready-work brief per division and folds identical `Dispatch integration
deferred` briefs into one row. The store still keeps one deferral per dispatch, because the merge looks it up by run ID.

Every garden run that is not a dry run queues each unpaused division's fresh findings in that division's inbox. The
message carries the finding lines, not just a pointer to the digest, and the new inbox item starts a sleeping desk.
Oversee is alerted only with `--notify`. An explicit `--output` or `--escalate` without `--notify` routes nothing.

## Verification

- Isolated list, digest, and upkeep replays live in `plugin/tests/test_bounded_lists_and_garden_prune.py`.
- Severity order, the closed list and the coverage filter are tested in `plugin/tests/test_garden_digest_order.py`.
- The architecture note [Bounded leader context](../architecture/bounded-leader-context.md) records the filter and
  retention rules.
