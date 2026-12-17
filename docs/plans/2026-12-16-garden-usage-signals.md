---
kind: plan
status: draft
created: 2026-12-16
last_verified: 2026-12-16
---

# Add evidence for model choice and prompt cost to Garden

Garden should show how Claude child agents got their models, measured token
shares when available, and an inventory of trusted prompt files. Only
repeated, verified heavyweight inheritance against a known lighter-model
policy should enter escalation.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** adding Garden usage signals, Claude child-model attribution,
  or prompt-cost evidence.
- **Search terms:** Claude inheritance, component token share, prompt inventory,
  Garden digest, escalation, h-20261216-1218-58ef.

## Goal

Address the Garden telemetry handoff `h-20261216-1218-58ef` using the expert
brief `b-20261216-2358-dc3c` and the
[reviewed repository revision](https://github.com/sengine-team/agent-practice-ops/commit/d94fcceba1067f1de93d3d9af7d8a6dbe0485ba4).
Phase 1 already reconciles input, output, and calls by role and host/model.
It counts explicit skill mentions, activations, and tool attempts with
coverage. It also reports per-turn input peaks and optional provider-wide
prompt-overhead percentiles. Garden reports usage and cache outliers.
Seven-day path churn and time to first actionable failure stay in
`garden_loop_health.py`.

The expert sampled eight recent Claude sessions. None of their 626 usage
records carried an overhead field. Five child traces matched by `agentId`
had observed child models. The model match gives evidence of the model
used. Inheritance needs its own evidence.

## Architecture

Add the `agent_ops.garden_usage_signals` leaf module.
`garden_usage_signals.py` aggregates typed evidence and renders concise
findings. `garden_usage_signals_io.py` reads bounded evidence and inventories
trusted prompt files. Extend `usage_events.py` with optional decoded event
fields and keep file and sibling resolution in `usage_events_io.py`.
If transcript archiving ships first, reuse its logical-path reader for
eligible child traces.

Use the existing scoped `UsageReport` sessions and activity. Filter samples
by event time against the Garden cutoff and report time. Deduplicate within
each scope using session and event or child identity. Report eligible,
observed, and unknown counts for each signal. Treat reads or scans that hit a
limit as partial coverage.

Collect signals in `garden_scan.collect_findings` and carry them through
`GardenFindings` and `GardenDigest`. Render them in the Markdown digest and
use `garden._persist_digests` to render each division's scoped evidence.
Expose structured signals and coverage in the `garden_cli.py` JSON payload.
Put policy findings in the division grouping and in `res.findings` for the
selected scope before the CLI calls `garden_escalate.escalate`.

## Tech Stack

Use Python's standard library, the existing usage decoders, Garden findings,
and the escalation ledger. Budget about 500 implementation lines for the new
leaf and its I/O. Reuse the existing timers.

Register both source files under `agent_ops.garden_usage_signals` and
propose `tests.garden_usage_signals` for `test_garden_usage_signals.py`.
Garden consumes the leaf and passes scoped session data. The leaf may use
usage-event I/O for evidence reads. During implementation, measure the
source and test budgets and obtain the applicable Sprawl approvals for the
registrations and import edges.

## Global Constraints

Preserve Phase 1 totals and existing dry-run behavior. Keep prompt bodies,
tool arguments, and raw child traces out of digests and escalation records.
Report missing evidence as unknown. Validate additional host formats before
classifying inheritance for those hosts.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 2 | 2 | 0 | One production leaf and one test module. |
| New external services or daemons | 0 | 0 | 0 | Garden runs on its existing timers. |
| New protocols or wire formats | 0 | 0 | 0 | Add fields to the existing Garden JSON output. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Reuse scoped usage, report rendering, and escalation. |
| New lines, estimated | unset | 750 | 0 | About 500 for the leaf, with about 250 for wiring and tests. |

## Library search

not needed: The existing decoders supply the evidence. The standard
library covers inventory and aggregation.

## Claude child-model provenance

Join the Claude `Agent` or `Task` call ID to its `tool_result`, extract
`agentId`, and resolve its sibling child trace within the same session.
Record the requested override, the parent model at spawn, `resolvedModel`
where present, and the observed child model with their evidence sources.
Require explicit inheritance provenance or a verified inherit setting
that applied at spawn. A missing override and a matching parent and child
model qualify as a candidate because independent defaults can match.
Keep conflicting evidence and missing links visible in coverage.

Escalate only distinct, verified heavyweight inheritances within the
window for a role with a known lighter-model policy. Use a stable finding
identity based on scope, host, role, and policy. Keep counts in the
existing `x<N>` suffix. Put model details, sample IDs, and window dates in
the digest so the same finding keeps its identity across passes. Reuse
Garden's current pass and escalation rules.

## Component token share and prompt inventory

Measure share only when a provider exposes native component rows and a
matching input-token denominator. Match the request, token basis, and cache
treatment before aggregating. Sum the measured numerators and denominators
over compatible covered requests. Where a trusted record identifies loaded
text, divide its UTF-8 byte count by four for a rough token estimate. Report
the formula and coverage with each estimate. If the loaded text or its
component is unknown, show `estimate unavailable`. Keep estimates out of
measured shares. File sizes are inventory data. Measured overhead by file
requires provider evidence tying that file to a request.

Inventory prompt files from trusted configured roots and applicable loader
metadata. Resolve references within those roots and reject path escapes.
Report file identity, scope, and size within a bounded scan. Mark files as
loaded only when a trusted load record supports the attribution. Keep
unobserved or inaccessible files visible as unknown coverage.

## Verify the signals

- Replay fixtures with explicit inherits, explicit overrides, matching
  defaults, missing links, and conflicting model evidence. Verify each maps
  to the expected status and only repeated policy violations escalate.
- Verify token shares on matching rows and denominators. Cover untimestamped
  rows, changed cache bases, duplicate events, and estimates. Confirm Phase 1
  totals stay the same.
- Verify inventory scope, path containment, partial scans, and load evidence.
  Assert that digests contain no prompt contents.
- Verify stable escalation across count changes and distinct passes. Preview
  the digest with escalation disabled before enabling the new finding.
