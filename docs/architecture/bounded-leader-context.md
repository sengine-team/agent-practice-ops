---
kind: architecture
status: built
date: 2026-12-12
last_verified: 2026-12-12
---

# How Ops keeps oversee and division-leader context bounded

Standing leaders read deterministic files and filtered command output. They do not ingest the full brief, decision, handoff, or event history on every turn.

## Agent Index

- **Kind:** architecture
- **Status:** built
- **Last verified:** 2026-12-12
- **Read when:** explaining why `brief list`, `decisions list`, `handoff list`, `events`, `garden/latest.md`, and a rotation handoff stay small.
- **Search terms:** context filtering, brief list, for-oversee, garden latest, garden prune, handoff_carry, events, retention.

## Shared list rules

Brief, decision, and handoff lists share one display policy. The default cap is 25 newest items. Summaries are collapsed to one line and cut at 140 characters unless `--full` is passed. `--limit 0` or `--all` lifts the cap. A footer reports omitted older items and the flags that show more.

When a division desk has `AGENT_OPS_DIVISION` or `AGENT_RUNS_DIVISION`, unscoped brief, decision, and handoff lists default to that division. `--all` skips that environment default. `--for-oversee` is a `brief list` flag and also skips the default. `agent-ops events` is not division-scoped.

## Briefs

`agent-ops brief list` filters before it applies the cap.

- Heartbeat briefs are omitted unless `--include-heartbeats` or `--all` is set. A heartbeat is a title that starts with `Dispatched worker ended a turn`, or a run-tagged brief that is not a worker result. The Stop hook holds this notice while the worker still has background work running, and `agent-ops clean` files it once that work ends (see [receipt-based clean](../features/receipt-based-clean.md)).
- With no division, no status, and no severity filter, the list keeps only `blocker` and `decision` briefs. `--for-oversee` does the same for General Staff, even when a division is named.
- Duplicate open briefs for the same run, or the same division, repo, and normalized title, collapse to the newest item. The line shows `(+N earlier)`.
- `--all` shows resolved, heartbeat, routine info, and duplicate briefs, and lifts the cap.

Garden digests use the same actionable filter. `garden/latest.md` and each `garden/divisions/<name>.md` show at most 25 actionable briefs per division and at most 50 system findings. Extra items are counted, with a pointer back to `agent-ops brief list --division <name>`.

## Decisions

`agent-ops decisions list` shows unresolved decisions by default. A row is unresolved when it has no `cleared`, `local_disposition`, or `answer`. Resolved rows are counted in the footer. `--all` includes them. Division scope follows the same environment default as briefs.

## Handoffs

`agent-ops handoff list` shows active handoffs by default. Done handoffs, obsolete decision receipts, and delivered inbox items are treated as retired unless `--all` or an explicit status asks for them. Standing build orders stay visible while they are open. Message text uses the same 140-character preview.

## Events

`agent-ops events` defaults to a 24-hour window unless `--all` is set. Compact output omits routine kinds: `adopt`, `claim`, `declare`, `end`, `goal-continuation`, `handoff-run`, `liveness-idle`, `mode-bound`, `plan-approved`, `state-reset`, `unit-done`, `unit-merged`, and `units-init`. The default compact cap is 50 events. `--raw` prints the filtered JSON lines after the same window and routine-kind filter. `--all` includes the routine kinds, lifts the 24-hour window, and lifts the cap.

## Garden latest.md

`agent-ops garden` writes `~/.local/state/agent-ops/garden/latest.md` and per-division digests. General Staff is told to read that report first, with the startup snapshot and `agent-ops brief list`. The digest is the roll-up. Leaders do not push routine status into the General Staff pane.

The digest includes open actionable briefs and Sprawl and Docs findings. It also lists ledgers, blocked Herdr agents, failed user systemd units, ad-hoc shell summaries, nightly-review notes, token and cache outliers, and stale records left after upkeep.

## Garden pruning

Each garden pass runs deterministic upkeep before it renders the digest. Default retention is 3 days. Heartbeat briefs archive after 24 hours, or sooner if retention is shorter. `--retention-days` changes the window. `--dry-run` reports the same counts without writing.

| Record | Archived | Kept and flagged |
| --- | --- | --- |
| Briefs | Resolved briefs, aged heartbeats, and aged `info` briefs | Open `decision` and `blocker` briefs stay. Ones older than retention are flagged stale in the digest. |
| Decisions | Cleared or locally disposed rows, acknowledged answers, aged non-question rows, and aged acknowledged-or-expired answers | The live active question stays unflagged. Other aged unanswered questions are flagged stale. |
| Handoffs | Done handoffs, obsolete receipts, and aged non-standing handoffs | Open standing orders stay. A handoff that another open handoff names in `--after` stays until that dependency clears. |

Archived rows append to JSONL under `archive/` in the Agent Ops state directory. A division-scoped garden pass prunes that division and its descendants. It writes `garden/divisions/<name>.md` and does not rewrite `garden/latest.md`.

## Handoff carry on leader rotation

When a standing leader rotates, the replacement prompt carries the prior handoff note through `handoff_carry`. The carried note stays under 4 KB, with 3,500 characters of body plus a restart reminder when a `## Session-local state` section is present. If the live note was archived in the last 30 minutes, the carry restores that archive and says so. Session-local state is kept up to 1,500 characters so the replacement can restart watches that ended with the previous session.

## Related records

- [Bounded leader context operator flow](../features/bounded-leader-context.md)
- [Decision routing](../features/decision-routing.md)
- [Standing handoffs](../features/standing-handoffs.md)
- [Leader rotation](../features/leader-rotation.md)
- [Token and cache telemetry](../features/token-cache-telemetry.md)
