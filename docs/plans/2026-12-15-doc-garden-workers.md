---
kind: plan
status: active
date: 2026-12-15
last_verified: 2026-12-15
---

# Deterministic doc-garden detection and doc-garden workers

Add deterministic documentation drift detection and cooldown-guarded doc-garden worker dispatch to `agent-ops garden`.

## Agent Index

- **Kind:** plan
- **Status:** active
- **Last verified:** 2026-12-15
- **Read when:** implementing, reviewing, or extending deterministic doc-drift scanning and doc-garden worker dispatch in `agent-ops garden`.
- **Search terms:** doc-garden, doc-drift, garden_docs, garden_escalate, garden_guardrails, agent-practice-docs, documentation drift, per-repo cooldown.
- **Relates to:** [garden follow-ups](2026-12-14-garden-followups.md), [interaction-boundary wake gaps](2026-12-15-interaction-boundary-wake-gaps.md).

## Goal

Keep repository manuals, `README.md`, reference/feature docs, and skills synchronized with recent feature, CLI, and configuration changes without manual prompting or spamming duplicate workers. Specifically:

1. Deterministically detect documentation drift during `agent-ops garden` repo scans from two signals:
   - Recent non-merge commits (7-day lookback window) touching feature, CLI, or configuration surfaces after the most recent documentation/manual/README/skill commit.
   - `agent-practice-docs check --strict --json` failures or stale/drifted findings (`stale`, `stale_report_only`, `contradiction`, `legacy_unverified`, `dangling`).
2. Dispatch scoped doc-garden workers (via `agent-ops dispatch <repo> <task> --mode build --workload docs --name doc-garden-<repo>`) when doc drift triggers either through `garden_escalate` Level 3 or an explicit `agent-ops garden --doc-garden` run, guarded by a per-repo 7-day cooldown and deduplication store.
3. Verify with unit tests, `just ci`, and `just test-install`.

## Architecture

Isolate doc-drift detection and doc-garden worker dispatch into two small focused files inside `agent_ops.garden` — `plugin/scripts/agent_ops/garden_docs.py` (detection) and `plugin/scripts/agent_ops/garden_docs_dispatch.py` (cooldown-guarded dispatch), with tests in `plugin/tests/test_garden_docs.py` (`tests.garden`) — so existing garden files see minimal edits, zero new cross-module edges are introduced, and merge conflicts with concurrent escalation work stay near zero:

- **Detection (`scan_repo_docs`):**
  - Invoked by `garden_scan.scan_repo(repo, run, now=now)`.
  - Runs `agent-practice-docs check --strict --json` when `agent-practice-docs.toml` exists: emits `<repo>: agent-practice-docs check failed` on nonzero exit (preserving existing contract) and `doc-drift (<repo>): agent-practice-docs flagged stale/drifted docs x<N>` when stale/drifted types appear in `summary.by_type`.
  - Runs `git -C <repo> log --no-merges --since=@<cutoff> --name-only --format=COMMIT:%h%x09%s` over a 7-day lookback window: walks commits newest-first, stops at the first commit that updates user-facing docs (`README.md`, `MANUAL.md`, `CHANGELOG.md`, `docs/**/*.md` excluding `docs/plans/` and `docs/handoff/`, or `skills/**`/`SKILL.md`), and counts newer commits touching CLI/config files or feature-intent source files. Emits `doc-drift (<repo>): recent feature/CLI/config commits without doc updates x<N>` when nonzero.
  - Because `garden_escalate` strips `x<N>` when deriving dedup keys, consecutive escalation passes advance smoothly even as additional commits land, and a landed doc commit at `HEAD` immediately clears the finding.
- **Dispatch & Cooldown (`dispatch_doc_garden` / `run_doc_garden`):**
  - Recognizes both `doc-drift (<repo>): ...` and `<repo>: agent-practice-docs check failed` findings and groups them by repository name.
  - Persists per-repo dispatch timestamps in one shared locked file (`garden/doc-garden-cooldowns.json`, protected by `divisions.file_lock`) with a 7-day cooldown (`_COOLDOWN_S = 7 * 86400.0`), written immediately after each successful dispatch so `--escalate` and global/division `--doc-garden` runs never bypass each other's cooldowns or clobber concurrent escalation state.
  - Resolves `<repo>` against loaded divisions and `projects_root()`, dispatches at most one doc-garden worker per escalation pass (and up to one per eligible repo on explicit `--doc-garden`) using `--mode build --workload docs --name doc-garden-<repo>`, and files an `info` brief on success or returns failed entries for `decision`-brief fallback.
  - Wired into `garden_guardrails.dispatch_level3` (routing doc-drift entries to `garden_docs_dispatch.dispatch_doc_garden` and non-doc entries to `_dispatch_guardrail`) and `garden_cli` (`--doc-garden` flag, respecting `--dry-run`).

## Tech Stack

Python 3.13+, `git`, `agent-practice-docs`, `agent-ops` CLI, `pytest`, `ruff`, `basedpyright`, and `agent-practice-sprawl`.

## Global Constraints

- Follow strict `ruff` and `basedpyright` typing with zero suppressions, zero Sprawl smells, and zero new cross-module import edges.
- Never mutate `agent-practice-sprawl.toml` or `.agent-practice-sprawl/baseline.json` without a verified division-lead + expert Sprawl grant; if Sprawl reports ungranted module registration or tight cap overflow, file a `decision` brief with exact measured lines and edges.
- Preserve existing `agent-ops garden` and `agent-ops garden --escalate` contracts (`--dry-run` writes nothing and dispatches nothing; existing `agent-practice-docs check failed` output and `garden_guardrails` behavior stay intact).
- Test with disposable temporary Git repositories and fake subprocess runners; never touch live host repos or state.

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
|---|---|---|---|---|
| New modules or packages | 6 | 0 | 0 | Registers `garden_docs.py` + `garden_docs_dispatch.py` in `agent_ops.garden` and `test_garden_docs.py` in `tests.garden`. |
| New external services or daemons | 0 | 0 | 0 | Reuses existing `agent-garden` and `agent-garden-escalate` timers. |
| New protocols or wire formats (shared contracts only) | 0 | 0 | 0 | `garden/doc-garden-cooldowns.json` stays internal to `agent-ops`. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Direct stdlib helpers over existing `ExecFn` and `briefs`. |
| New lines, estimated | unset | 500 | 0 | ~320 lines across `garden_docs*.py` and wiring, ~180 lines unit tests. |

## Library search

not needed: uses Python stdlib (`re`, `json`, `time`, `pathlib`) plus existing `git`, `agent-practice-docs`, and `agent-ops dispatch` subprocess runners already used in `agent_ops.garden`.

## Sprawl grant record

Overseer approved redesign of agent_ops.garden: agent-practice: 2026-12-15: "Register garden_docs.py (185) and garden_docs_dispatch.py (174) in agent_ops.garden at measured budget_lines 1384 with zero new cross-module edges (lead decision b-20261215-1440-fd0a, redesign grant b-20261215-1436-6cde, expert b-20261215-1440-8d64)."

Overseer approved redesign of tests.garden: agent-practice: 2026-12-15: "Register test_garden_docs.py (323) in tests.garden at measured budget_lines 1062 (lead decision b-20261215-1440-fd0a, redesign grant b-20261215-1436-6cde, expert b-20261215-1440-8d64)."
