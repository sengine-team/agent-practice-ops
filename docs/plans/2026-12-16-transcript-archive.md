---
kind: plan
status: draft
created: 2026-12-16
last_verified: 2026-12-16
---

# Archive cold transcripts without losing usage history

Keep cold transcript bytes in a sibling `.jsonl.zst` file. Enable every reader
before removing an original. A fresh dashboard database must reproduce the
same history from the archived bytes.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** changing transcript retention, usage readers, or dashboard
  source refresh.
- **Search terms:** cold transcripts, zstd, logical path, SHA-256, rebuild parity,
  archive eligibility.

## Goal

Reduce disk use on the host that owns the transcripts. Keep the original
logical path, host, session key, and event times. Preserve bindings, stored
usage summaries, and Grok's `usage.json`.

The cold-transcript expert brief `b-20261216-2358-7b28` documents the
[reviewed repository revision](https://github.com/sengine-team/agent-practice-ops/commit/d94fcceba1067f1de93d3d9af7d8a6dbe0485ba4).

## Architecture

Add the `agent_ops.transcript_archive` leaf module. Its
`transcript_archive.py` owns eligibility, logical-path resolution, reads,
source stamps, publication, verification, and removal.
`transcript_archive_cli.py` supplies an explicit host-local preview and apply
command through `cli.py`. Existing cleanup jobs, hooks, and HTTP requests
stay outside the archive write path. Git worktree proofs stay in
`cleanup_prune.py`.

Use the sibling filename and existing bindings to recover the logical path,
host, and session key. Event times remain in the original JSONL bytes.

| Consumer | Archive behavior |
| --- | --- |
| `usage_events_io.py` | Resolve and read compressed sources, including Grok activity siblings. Keep record decoding pure in `usage_events.py`. |
| `token_usage_parsers.py` and `token_usage_loader.py` | Resolve aliases, discover archives through existing logical paths, and refresh from the resolved file. Derive session keys from the original logical path. Prefer the live file while both exist. |
| `dashboard_index_live.py` | Stamp the actual usage and activity files. A source changing from live to compressed triggers a whole-source refresh using `dashboard_index_facts.py`. |
| `dashboard_index.py` and `dashboard_index_source.py` | Keep ownership of derived SQLite data and seekable byte-offset checkpoints for hot files. Replay cold files through whole-source refresh. |
| `garden_determinism_io.py` | Preserve the existing head, tail, and gap limits with bounded-memory streaming. Defer removal for affected files if the audit still requires fast random access. |

Inventory direct readers before enabling removal. Cover active provider hooks,
discovery by file glob, and Claude child traces if the Garden usage design
ships first. A missing source follows the existing missing-data path. An
unreadable archive fails the refresh before any replacement or removal of
existing facts. Check decompressor exit status even when it emitted valid
records before failing.

## Tech Stack

Use Python's standard library and the host's `zstd` CLI. Budget about 480
implementation lines for the new leaf and its CLI. Add no Python dependency.
If `zstd` is unavailable, fail archive operations before changing files.

Register the two source files under `agent_ops.transcript_archive` and
propose `tests.transcript_archive` for `test_transcript_archive.py`. Keep the
leaf independent of other Agent Ops modules. Its consumers are the CLI,
usage events, token usage, the dashboard index, and the determinism audit.
During implementation, measure the source and test budgets and obtain the
applicable Sprawl approvals for the registrations and import edges.

## Global Constraints

Preview is read-only. Apply accepts only allowlisted, owner-controlled regular
`.jsonl` files with positive evidence that the session has ended and passed
the configured cold-age cutoff. Age alone is insufficient. Skip sources
with uncertain ownership or liveness, links, or active writers. Keep all
transcript content local and restrict archive and temporary-file access to
the owner.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 2 | 2 | 0 | One production leaf and one test module. |
| New external services or daemons | 0 | 0 | 0 | The command runs on demand. |
| New protocols or wire formats | 0 | 0 | 0 | Existing JSONL in standard zstd frames. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Direct file operations and existing readers. |
| New lines, estimated | unset | 750 | 0 | About 480 for the leaf, with about 270 for wiring and tests. |

## Library search

not needed: The standard library provides file operations and hashing.
The host's `zstd` command provides compression and decompression.

## Publish and remove the original

1. Resolve the candidate inside an allowed root without following symlinks.
   Serialize archive attempts for the same source. Open the original and
   record its identity, size, and timestamps. Recheck eligibility under a
   provider-supported exclusion from writers. If exclusion cannot be
   established, leave the original in place.
2. Stream the opened file through `zstd` to an owner-only temporary sibling
   while hashing the original bytes with SHA-256. Decompress the temporary
   archive and compare its SHA-256 and byte count to the original.
3. Flush the verified file, publish it atomically without overwriting an
   existing sibling, and sync the directory. On retry, reuse an existing
   sibling only after verifying it against the current original. Report
   mismatches for inspection.
4. Recheck the opened source and directory entry under the same writer
   exclusion. Unlink only the verified original and sync the directory.
   A failed check leaves the original in place. An interrupted operation
   may leave both files. A verified archive can restore the original
   atomically, with its owner-only permissions, before a reader rollback.

## Verify readers before deletion

1. Test byte-for-byte round trips and recovery in disposable directories.
   Cover changed sources, active sessions, links, existing siblings,
   truncated archives, decompressor failures, and interrupted publication.
2. Deploy archive-aware readers first. Compare results with and without the
   originals on a fixture copy. Include Grok's separate usage and activity
   files and Garden's bounded head, tail, and gap behavior.
3. Rebuild into an empty SQLite database from the archived fixture. Compare
   source IDs, totals, activity, and context against the uncompressed run
   using identical scope, clock, and dashboard window. Repeat with a corrupt
   archive and verify a failed refresh preserves the existing database.
4. Preview on the host before enabling apply. Pause apply on a reader or
   parity failure. Restore the originals before rolling back readers.
