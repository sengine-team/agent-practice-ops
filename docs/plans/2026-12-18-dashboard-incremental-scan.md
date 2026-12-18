---
kind: plan
status: draft
created: 2026-12-18
last_verified: 2026-12-18
---

# Avoid parsing unchanged dashboard sources

Move source checks ahead of transcript parsing and keep the collector within its complexity limits. This plan covers the minimal module split for handoff `h-20261218-1226-99b2`; implementation is a separate task.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** implementing incremental dashboard scans or changing their source checkpoints.
- **Search terms:** dashboard collector, transcript deduplication, archive stamps, incremental scan, binding skip.

## Current behavior and scope

`dashboard_index_live.py` refreshes stored records and loads bindings before checking its in-memory signatures. The signatures avoid rebuilding facts, but they do not avoid the earlier transcript reads. Investigation brief `b-20261218-1228-1b64` records the workload and correctness requirements. The attempted fix in brief `b-20261218-1259-9984` passed tests but exceeded the file complexity limit and the binding-skip parameter limit.

Extract a small helper module, `plugin/scripts/agent_ops/dashboard_index_stamps.py`, inside the existing dashboard package. It owns source-path deduplication, source and metadata stamps, persisted fact-checkpoint lookup, and the binding-skip decision. Keep scan orchestration and publication in `dashboard_index_live.py`. Keep SQLite ownership in `dashboard_index.py`. Use a small typed dataclass or context object for inputs shared by skip decisions, rather than passing a long parameter list. Register the module and its import edges under the applicable Sprawl rules. Measure both files and keep the live collector under its complexity limit.

## Implement the incremental scan

1. Resolve logical transcript paths under the existing provider and archive rules before parsing. Deduplicate stored records, bindings, and routes by resolved source. Preserve existing stored-record precedence, session identity, and attribution. Do not let a duplicate suppress a distinct source or change the selected metadata.
2. Stamp every input that can change the resulting facts or attribution: the resolved transcript and archive identity, Grok activity sidecar, stored record or binding metadata, and route metadata as applicable. Include nanosecond modification time and size. Retain archive identity and change metadata from `source_stamp`. A live-to-archive transition, replacement, rotation, missing input, or metadata change must invalidate the prior stamp. Treat an uncertain stamp as changed.
3. Use a stable pre-parse lookup key based on the resolved logical path and binding identity. Persist its mapping to the parsed session source ID. Include host and attribution inputs in the identity so distinct bindings are not conflated. Build this mapping during a successful parse. Old indexes without it take the safe rebuild path.

   Look up the persisted fact checkpoint through this mapping before loading a transcript. Existing whole-source checkpoints contain placeholder file metadata, so they alone do not establish stamp equality. Store a versioned stamp with the matching source ID and facts, or add equivalent persisted state. Publish stamps, facts, and removals atomically in the existing refresh transaction. Old or absent checkpoints must trigger a safe rebuild. A failed parse or unreadable archive must leave the previous committed refresh intact.
4. Skip parsing a binding only when its complete current stamp matches a persisted checkpoint and its indexed facts remain valid for the current window. Preserve its source ID in the scan's seen set so removal does not delete unchanged facts. Skip an out-of-window source only when a reliable activity or updated timestamp proves it is outside the cutoff. Otherwise, parse it. Reevaluate expiry as time advances and remove sources that disappear or leave the window.
5. Keep changed-source fact generation and archive decoding semantics intact. The investigation also recommends streaming changed transcripts and decompression with bounded memory; treat that as follow-up work unless required for this split, and do not claim this plan delivers it.

## Verify correctness and scan cost

Use deterministic fixtures and a fixed clock. Instrument the actual transcript parser across a complete collector refresh, including stored records, bindings, routes, and fact generation. Seed persisted facts for 250 unchanged transcripts, then change one source. The incremental scan must parse at most one transcript. A subsequent unchanged steady-state rescan must parse zero. Check the resulting facts against a full rebuild, not just the call count. Repeat after reopening the index to prove persisted checkpoints work across restarts.

Test duplicate bindings and aliases, unchanged archives, live-to-archive transitions, changed and rotated files, Grok sidecars, changed attribution metadata, missing or unreadable inputs, and transaction rollback. Test cutoff boundaries, advancing time, removal, and sources with unreliable timestamps. Compare facts and source IDs with a full rebuild under the same clock and window. Verify that unchanged sources are retained and changed sources are replaced exactly once.

Run the targeted tests, Sprawl checks, and `just ci`; run `wait-for-cpu` first when installed. Record parse counts and any benchmark separately from correctness. If checks fail, keep the prior implementation and investigate before rollout. Reverting the implementation must retain a usable index or rebuild it from source; do not deploy the change as part of this plan.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 1 | 1 | 0 | Extract one production helper; extend existing tests. |
| New external services or daemons | 0 | 0 | 0 | Reuse the existing collector. |
| New protocols or wire formats | 0 | 0 | 0 | Use the existing SQLite index. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | A small context object groups skip inputs. |
| New lines, estimated | unset | 300 | 0 | Estimate 120 helper, 60 net existing modules, and 120 tests; measure during implementation. |

Measure the helper, live collector, changed index modules, and tests against their applicable Sprawl limits. Register the helper and import edges; resolve any overage before implementation lands.

## Library search

Not needed: Python's standard library and the existing archive and SQLite helpers supply the required operations. The work adds no dependency.
