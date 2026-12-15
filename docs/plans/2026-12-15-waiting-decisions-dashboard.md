---
kind: plan
status: active
date: 2026-12-15
last_verified: 2026-12-15
---

# Waiting-decisions dashboard by escalation tier

Add a deterministic, read-only `agent-ops decisions dashboard` command (with `--json` and `--watch`) backed by Agent Ops decisions, briefs, and handoffs, plus a design proposal for optional Omarchy bar widget and local web view extensions built on the same `--json` feed.

## Agent Index

- **Kind:** plan
- **Status:** active
- **Last verified:** 2026-12-15
- **Read when:** inspecting, maintaining, or extending `agent-ops decisions dashboard`, its `--json` schema, or proposing an Omarchy bar widget or local web view over waiting decisions.
- **Search terms:** waiting decisions dashboard, decisions dashboard, owner-required, oversee-qualification, division-review, unrouted, stale, Omarchy bar widget, local web view, h-20261215-1517-3fc6.
- **Relates to:** [decision routing](../features/decision-routing.md), [bounded leader context](../features/bounded-leader-context.md), [approval authority table](2026-12-13-approval-authority-table.md).

## Goal

Fulfill owner request `h-20261215-1517-3fc6` (2026-12-15 10:17 EST): give the owner an at-a-glance view of every waiting decision and the exact escalation level holding it, without having to ask an agent or dig through raw JSON files. Specifically:

1. Ship a deterministic CLI command `agent-ops decisions dashboard` supporting `--json`, `--watch` (`--interval`), `--division`, `--stale-hours`, `--limit`, and `--all`.
2. Group all waiting decisions across `decisions.json` and open decision-severity briefs into four ordered levels:
   - `owner-required`: qualified owner choices and `owner-required` gates (highlighting the single `[ACTIVE]` question in `agent-ops decisions next`).
   - `oversee-qualification`: open decision briefs awaiting General Staff verification and qualification.
   - `division-review`: items returned to an owning division lead (`division-review` / `authorized-route`) or routed Herdr dialogs.
   - `unrouted/stale`: unobserved open decision briefs not yet ingested by `decisions tick`, unrouted Herdr dialogs, orphaned brief records, reappeared stale answered dialogs, recovery-escalated dialogs, and unqualified or division-review items older than `--stale-hours` (default 24h).
3. Surface age, division, repo, title, `owner_initiated` flag, staleness/reason, and a concrete `next_action` for every item, prioritizing active and owner-initiated items and longest-waiting items first.
4. Propose optional read-only UI surfaces (Omarchy bar widget and local web view) consuming the stable `--json` feed without duplicating classification logic.

## Architecture

### Shipped CLI & JSON feed (`decision_dashboard*.py`)

Isolate collection, classification, signal predicates, rendering, and `--watch` streaming into four focused sibling files (`decision_dashboard.py`, `decision_dashboard_classify.py`, `decision_dashboard_render.py`, `decision_dashboard_signals.py`, intended for `agent_ops.list_views`, with unit and CLI tests in `plugin/tests/test_decision_dashboard.py` under `tests.context_filtering`). `decisions_cli.py` stays within its existing `agent_ops.decisions` line budget and introduces zero new cross-module import edges by passing `decision_records.list_decisions` as a loader callback.

- **Read-only local sources:** reads `decisions.json` (via the passed loader), open `severity == "decision"` briefs via `briefs.list_briefs()`, and handoffs via `handoffs.list_handoffs(include_done=True)`. Never spawns subprocesses or mutates state.
- **Owner-initiated detection:** marks `owner_initiated: true` when explicitly set on the record, when title/summary contains an owner-origin marker (`owner request`, `owner directive`, `owner direction`, `owner order`, `owner rule`, `owner asked`, `owner-initiated`), or when provenance/text cites a handoff ID whose handoff title/message originated from the owner (excluding `Owner answer (...)` route receipts).
- **JSON feed contract (`schema_version = 1`):**
  - Single-shot `agent-ops decisions dashboard --json` emits one indented JSON object with `schema_version`, `generated_at`, `division_filter`, `stale_after_seconds`, `total_waiting`, `counts` (keyed by the four tier names), `owner_initiated_count`, and ordered `tiers[]`.
  - Streaming `agent-ops decisions dashboard --watch --json --interval 5` emits one compact NDJSON object per refresh tick and exits `0` cleanly on `KeyboardInterrupt`.

### Proposed Extension 1: Optional Omarchy bar widget (Quickshell QML)

Built strictly as a thin read-only consumer of `agent-ops decisions dashboard --watch --json` (or timer-polled `--json`) installed via copied artifact into `~/.config/omarchy/plugins/ntw.decisions/` (never symlinked to a git checkout; verified first in `gui-sandbox` per machine rules):

- **Bar pill:** compact count indicator driven directly from `.counts["owner-required"]`, `.counts["oversee-qualification"]`, and `.total_waiting`:
  - Accent/alert badge when `owner-required > 0` (e.g., `4 !` or `4 / 12`), muted indicator when only `oversee-qualification` or `division-review` items wait, hidden or dim `0` when clear.
  - Extra dot or highlight when `owner_initiated_count > 0` so owner-initiated items cannot silently wait.
- **Popup card on click:** renders the four `tiers[]` groups in order, showing `[ACTIVE]`, `[OWNER]`, age, division, repo, truncated title, and `next_action`, with a one-click copy action for the exact `agent-ops decisions ...` command and an optional "Focus oversee" action via Herdr.
- **Zero duplicated logic:** all tiering, staleness, and `owner_initiated` rules remain in `agent-ops decisions dashboard --json`.

### Proposed Extension 2: Optional local web view

For deeper inspection when dozens of waiting items accumulate across divisions, a tiny localhost-only read-only viewer (`127.0.0.1` loopback only, on-demand or optional user service) backed by the exact same `--json` feed:

- **Backend:** spawns or calls `agent-ops decisions dashboard --json --all` on request (or tails `--watch --json` to push Server-Sent Events to open browser tabs). No database, no external network calls, no state mutations.
- **UI:** four collapsible tier columns/sections (`Owner Required`, `Oversee Qualification`, `Division Review`, `Unrouted / Stale`) with client-side filters for division, `owner_initiated` only, stale toggle, search by repo/title, age badges, and copyable `next_action` CLI snippets.
- **Upgrade path:** stays strictly read-only in phase 1; any future interactive answer/close action would remain gated behind explicit owner confirmation and the existing `agent-ops decisions` CLI commands.

## Tech Stack

- **Shipped CLI:** Python 3.13+ stdlib (`argparse`, `dataclasses`, `json`, `re`, `sys`, `time`) plus existing `agent_ops` modules (`briefs`, `divisions`, `handoffs`, `list_format`, `jsontypes`), verified with `ruff`, `basedpyright`, `pytest`, `agent-practice-docs`, and `agent-practice-sprawl`.
- **Proposed extensions (deferred, not built in this change):** Quickshell/QML for the Omarchy bar widget; Python stdlib `http.server` + static HTML/vanilla JS (zero external packages) for the optional local web view.

## Global Constraints

- Strictly read-only: `agent-ops decisions dashboard` must never mutate `decisions.json`, briefs, handoffs, or Herdr state, and must never shell out to Herdr or remote hosts.
- Deterministic output: injectable `now`, `WatchRuntime`, and decision loader keep unit tests fast, offline, and flake-free.
- Keep `agent_ops.decisions` within its existing `budget_lines = 1040` and introduce zero new cross-module import edges.
- Never edit `agent-practice-sprawl.toml` or `.agent-practice-sprawl/baseline.json` without a verified division-lead + expert Sprawl grant; file a `decision` brief with exact measured lines for registering the new sibling files.
- Any future Omarchy bar widget or web view must deploy built/copied artifacts (never symlinked into a git working tree) and pass isolated `gui-sandbox` verification before live install.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
|---|---|---|---|---|
| New modules or packages | 6 | 0 | 0 | Adds sibling files `decision_dashboard*.py` for `agent_ops.list_views` and `test_decision_dashboard.py` for `tests.context_filtering`. |
| New external services or daemons | 0 | 0 | 0 | CLI is on-demand read-only; bar widget and local web view are proposed follow-ups only. |
| New protocols or wire formats (shared contracts only) | 0 | 0 | 0 | Internal `--json` report payload owned by `agent-ops`; external widgets are deferred proposals. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Direct stdlib dataclasses and formatting helpers over existing stores. |
| New lines, estimated | unset | 1300 | 0 | ~729 nonblank lines across `decision_dashboard*.py` + 4-line CLI wiring, ~569 nonblank lines unit/CLI tests. |

## Library search

not needed: uses Python standard library (`argparse`, `dataclasses`, `json`, `re`, `sys`, `time`) and existing `agent_ops` modules with zero third-party dependencies.
