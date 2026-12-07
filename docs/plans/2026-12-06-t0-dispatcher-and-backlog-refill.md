---
kind: plan
status: active
date: 2026-12-06
last_verified: 2026-12-06
---

# T0 watch, Standing Orders, and role-scoped hooks

## Agent Index

- **Kind:** plan
- **Status:** active
- **Read when:** implementing deterministic worker refill (`agent-runs tick`), Standing Orders, session-bound role gates, `liveness-idle` alarms, tier-to-model routing, or fixing branch/module blockers exposed by the Book Workbench pilot.
- **Relates to:** [ADR 0003: Tiered role hierarchy, T0 dispatcher, Standing Orders, and role hooks](../adr/0003-agent-hierarchy-t0-dispatcher-and-tiering.md), [ADR 0002: Seven-module split](../adr/0002-split-agent-runs-into-seven-modules.md), and [Plugin reference](../../plugin/README.md).
- **Search terms:** agent-runs tick, T0 dispatcher, Standing Orders, Decision Brief, session role, Coordinator, Architect, liveness-idle, backlog refill, tier config, consult gate, Book Workbench.

## Goal

Eliminate the "stopped early with open backlog" failure seen in Book Workbench run `r-20261205-2356-bc6c` without introducing LLM status-polling manager agents. Add a timer-driven deterministic T0 dispatcher (`agent-runs tick`), explicit **Standing Orders** with additive delegated approval, **session-bound execution-mode gates** (`route | plan | consult | research | build | review`), and **T2-build-first → T3 escalation** routing.

## Architecture

All changes respect `agent-practice-sprawl.toml`'s `may_import` graph (after a prerequisite charter amendment for new files and tight budgets):

- **`agent_runs.base`** (`tiers.py` — new file, pure dataclasses/mapping):
  - Define pure tier-resolution types `(kind, cli_args)` and tier constants (`T1 | T2-light | T2-build | T3`) so `rules`, `units`, `workers`, `hook`, and `cli` share them with zero `may_import` violations.
  - Record role session bindings in `run.json` (`roles: {coordinator, architect}`) and session role in `SessionState`.
- **`agent_runs.units`** (`units.py`, `standing_orders.py` — split out of `units.py`, `integration.py`, `ledger.py`, `modules.py`):
  - Keep `UnitStatus` closed at its four existing values (`todo | claimed | done | blocked`); derive consult-blocking from the ledger (`consult_required` minus a recorded `"consult"` ruling for `(unit, plan_sha)`, or `blocked` with a consult reason) so `restore_units` never resets it.
  - Extend `Unit` with optional columns: `tier` (default `T2-build`), `mode` (`route | plan | consult | research | build | review`, default `build`), `irreversibility` (`0..5`, default `1`), and `consult_required` (auto-true when `irreversibility >= 3`). Preserve backward compatibility so existing approved `units.json` loads cleanly without tripping the approval hash.
  - Parse `## Standing Orders` in `standing_orders.py` bound to the owner-authorized `plan_sha`: `allow_proposed_up_to_rev` (explicit `None` when disabled — never `0`), `allow_proposed_research` (bool), single canonical `max_workers`, `max_t3_consults`, `backlog_paths` / `backlog_cmd` (repo-agnostic; no hardcoded Agent Practice Docs parsing in `units.py`), and `hard_stops`.
  - Implement additive `units init` auto-approval under Standing Orders: preserve existing approved rows untouched, classify new unit risk independently (unknown → discovery or owner; Coordinator cannot self-grade downward), require `irreversibility <= allow_proposed_up_to_rev` and a favorable Architect ruling before spawn, and invalidate `done`/consult rulings whenever scope, role, reversibility, or check changes.
  - For `--base <ref>`: `ensure_integration` already defaults to the supplied repository's `HEAD`; retain locked record-before-create semantics, allow an explicit `--base <ref>` override on first init, and reject conflicting retries.
  - Give `researcher` units a non-merge completion path (ledger completion record + Finding Memo without requiring an `integrate` merge commit) and exclude read-only roles from `MAX_WORKERS` write slots.
- **`agent_runs.rules`** (`config.py`, `decide.py`):
  - Parse `[tiers]` in `~/.config/agent-runs/config.toml` into `agent_runs.base.tiers` types (no subprocess calls inside `agent_runs.rules`). Keep `decide.py` pure — `hook.py` bridges stall `Decision` outputs into `ledger.py`.
- **`agent_runs.workers`** (`dispatch.py` — new file, `spawn.py`, `integrate.py`, `fleet.py`):
  - Add `--model` / `cli_args` support to `spawn.py` (extending beyond `--kind claude|codex|grok` only).
  - Implement single-pass deterministic `tick(run_id, dry_run, wake)` in `dispatch.py` under a non-blocking per-run `tick.lock`:
    1. Run `integrate.integrate(..., keep_going=True)` directly as a **sessionless T0 integrator** (stripping `CLAUDE_CODE_SESSION_ID` / `CODEX_THREAD_ID` so `integrator_refusal` never rejects it).
    2. Reuse `units.claimable()` (note: lease expiry is already computed on read in `claims.py`; no separate lease-reaping pass is needed).
    3. Count pending launches toward the single canonical worker cap and **atomically reserve worker slots** before releasing locks for Git/Herdr/Collie calls, preventing duplicate spawns between concurrent `tick` and manual `spawn`.
    4. Enforce the consult gate at both `tick` and `spawn` (checking recorded Architect rulings bound to `(unit, plan_sha)` and requiring independent cross-family T3 review before a rev-3 merge).
    5. **Liveness & role wake:** Compute a deterministic `(units_state, backlog_fingerprint)` via configured `backlog_paths`/`backlog_cmd`. Wake the Architect for consult-blocked units, or emit `liveness-idle` and wake the Coordinator when `active_workers == 0`, `ready_units == 0`, deadline has not passed, and authorized backlog/discovery work remains. **Record wake fingerprints only after delivery succeeds**; if the role session is unreachable or `collie` fails, fall back to `notify.py`.
- **`agent_runs.hook`** (`scope_gate.py`, `hook.py`):
  - Derive session role from recorded state (`run.json` role slots + `SessionState` + approved `Unit.role` on claim), never trusting `AGENT_RUNS_ROLE` env var alone. Missing or mismatched identity grants no privileged mutation.
  - Enforce role write-isolation in `PreToolUse` (shipping `worker` + `researcher` read-only execution gates first, then `coordinator` + `architect` once those sessions are bound).
  - On Worker `PostToolUse` (`agent-runs units done`) or `Stop`: after session and run locks release, launch `agent-runs tick` **detached** (`start_new_session=True`, debounced) — never synchronously inside `AFTER_LOCKS`.
  - On Coordinator `Stop`: honor `stop_hook_active`, cap block count (`WRAP_BLOCKS`), never block when workers/consults are in flight, when draining, when expired, or when a veto/unavailable role blocks progress, and block only when the reply names a concrete runnable command.
  - Bridge stall `Decision` triggers from `decide.py` into `ledger.py` inside `hook.py`.
- **`agent_runs.cli`** (`cli_parallel.py`):
  - Add `agent-runs tick <run-id> [--dry-run] [--wake]`, `agent-runs consult record <unit> --verdict <path>`, and `agent-runs units block <unit> --reason <text>`.
  - Enforce caller authority directly at each operation (`consult`, `block`, `unblock`, `spawn`, `resume`, `integrate`); restrict `unblock` on consult/engineering blocks to the recorded Architect or Owner.

## Complexity budget

| item | budget | planned | over by | reason |
| --- | --- | --- | --- | --- |
| new modules or packages | 0 | 0 | 0 | Reuses ADR 0002's seven modules; adds internal files `tiers.py`, `standing_orders.py`, `dispatch.py` |
| new external services or daemons | 0 | 0 | 0 | Uses host `systemd --user` timer invoking single-pass `agent-runs tick` |
| new protocols or wire formats | 0 | 0 | 0 | Extends existing `units.json`, `run.json`, and `ledger.jsonl` JSON schemas backward-compatibly |
| new abstraction layers or wrappers around a framework | 0 | 0 | 0 | Pure stdlib dataclasses and functions over existing `herdr`, `collie`, and `fcntl.flock` |
| new lines | 1500 | 1330 | 0 | Source + tests across `base` (+120), `units` (+250), `workers` (+350), `hook` (+350), and `cli` (+260) |

Per-module Sprawl headroom (from `agent-practice-sprawl measure`):
- `agent_runs.base`: ~1,627 / 1,872 (~245 headroom; +120 planned for `tiers.py` and officer session fields)
- `agent_runs.units`: 3,785 / 4,349 (564 headroom; `units.py` is at 849 lines, so `standing_orders.py` splits out to keep `units.py` ≤ 800)
- `agent_runs.workers`: 3,750 / 4,311 (561 headroom; +350 planned for `dispatch.py` and `spawn.py` `--model`)
- `agent_runs.hook`: ~5,605 / 6,446 (~841 headroom; +350 planned for role gates, detached tick, bounded Coordinator `Stop`, stall→ledger bridge)
- `agent_runs.cli`: 1,206 / 1,387 (181 headroom; +260 planned — requires +79 line budget amendment in Prerequisite before Phase 2)

## Library search

not needed: `agent-practice-runs` is a Python 3.12+ standard-library-only plugin; periodic idle scheduling uses the host's native `systemd --user` timer, file locking uses stdlib `fcntl.flock` (matching `integrate.lock` and `run.json.lock`), and TOML/JSON/subprocess already use stdlib `tomllib`, `json`, and `subprocess`.

## Tech Stack

- Python 3.12+ standard library only (matching `plugin/scripts/agent_runs/`).
- Existing `herdr` and `collie` CLI integrations in `spawn.py` and `fleet.py`, plus `systemd --user` timer unit for periodic `agent-runs tick`.
- `pytest`, `ruff`, `basedpyright`, `agent-practice-docs check --strict`, and `agent-practice-sprawl check` via `just ci`.

## Global Constraints

- **No failClosed hooks:** Hooks remain fail-open (`exit 0` on error); `tick` launched from hooks is always detached and debounced, never synchronous inside `AFTER_LOCKS`.
- **No LLM status polling:** `tick` executes purely deterministically (T0) with zero model calls. Officers wake only on state transitions or alarms.
- **Authority enforced at the operation:** Role checks happen inside the command/gate operations against recorded `run.json`/`SessionState`/unit state, never relying on environment variables alone.
- **Single writer per surface:** Never allow two writable workers to claim overlapping modules. Read-only `researcher` units never hold write leases or consume write-worker slots.
- **Deduplicated, delivery-verified wakes:** Record wake fingerprints only *after* `collie` delivery succeeds; fall back to `notify.py` when an officer is unreachable.

## Implementation phases

### Prerequisite — Sprawl charter & budget alignment
1. Amend ADR 0002 / `agent-practice-sprawl.toml` to charter `tiers.py` (`agent_runs.base`), `standing_orders.py` (`agent_runs.units`), and `dispatch.py` (`agent_runs.workers`), and adjust `agent_runs.cli` / `units` / `workers` line budgets based on measured headroom.

### Phase 1 — Delegated approval, Standing Orders, and research units
1. Implement `standing_orders.py` (`## Standing Orders` parser bound to `plan_sha`, explicit `None` sentinel for `allow_proposed_up_to_rev`, single canonical worker cap, repo-agnostic `backlog_paths` / `backlog_cmd`).
2. Add optional `tier`, `mode` (`route | plan | consult | research | build | review`), and `irreversibility` columns to `units.py` with backward-compatibility tests confirming existing approved `units.json` loads cleanly.
3. Implement additive Standing-Orders auto-approval in `init_units` (preserving existing rows, independent risk classification, invalidating `done`/consult rulings when authorization fields change) and `--base <ref>` override validation on `ensure_integration`.
4. Implement read-only `researcher` non-merge completion path and exclude read-only roles from `MAX_WORKERS` write slots.

### Phase 2 — Session-bound role gates and Architect operations
1. Record role bindings in `run.json` and role in `SessionState` on `start`/`spawn`; enforce authority directly at `consult record`, `units block`, `units unblock`, `spawn`, `resume`, and `integrate` (binding consult rulings to `(unit, plan_sha, verdict)` and requiring independent T3 review before a rev-3 merge).
2. Ship `build` + `research` read-only execution gates in `scope_gate.py` first, then `route`, `plan`, and `consult` gates once those sessions can be bound.
3. Add bounded Coordinator `Stop` hook in `hook.py` (honoring `stop_hook_active`, `WRAP_BLOCKS`, in-flight workers/consults, drain/expiry/veto escape paths, and concrete runnable command requirement) and stall→ledger bridging in `hook.py`.

### Phase 3 — T0 Watch (`agent-runs tick`), tier routing, and recovery
1. Add `agent_runs.base.tiers` + `[tiers]` parsing in `config.py`, and add `--model` / `cli_args` support in `spawn.py`.
2. Implement `tick()` in `dispatch.py` under non-blocking `tick.lock`: sessionless T0 `integrate.integrate(..., keep_going=True)`, atomic slot reservation counting pending launches, `claimable()` reuse, consult-gate enforcement at both `tick` and `spawn`, and `--dry-run` with zero side effects.
3. Add periodic `systemd --user` timer as primary trigger + detached (`start_new_session=True`) post-lock hook nudge on Worker `units done` / `Stop`.
4. Implement delivery-verified officer wakes (`collie` → `notify.py` fallback) with post-delivery fingerprint recording.

### Phase 4 — Recovery proof and docs alignment
1. Prove unattended recovery with targeted tests: simultaneous `tick` + manual `spawn`, crash after launch, failed wake delivery, missed final hook, idle run with 0 live sessions, stale consult rulings, Coordinator `Stop` re-entry, zero-side-effect `--dry-run`, and the Book Workbench 3-accepted + 34-Proposed scenario.
2. Update `plugin/skills/orchestrate-run/SKILL.md` and `plugin/README.md` with tiered roles, Standing Orders, `tick`, role gates, escalation rubric, and the Decision Brief format.
3. Run `just ci` and verify all tests, strict docs checks, and Sprawl checks pass.

### Deferred (Phase 5+, after single-dispatcher + single-role recovery is proven)
1. **Omarchy dynamic quota routing:** Optional, time-bounded `omarchy agent account list --json` integration with deterministic eligible fallback (once schema and `agy`/alias coverage are verified).
2. **Automated 3-model blind Architect panels in `tick`:** Until proven, multi-model blind panels are triggered manually/on-demand rather than auto-spawned by `tick`.
3. **Auditor (`auditor`, S3\*) role & Owner-intervention defect logging:** Off-hot-path weekly rework/hook/escalation review and logging manual rescues as harness defects.
4. **T1 stall triage:** Cheap-model triage of ambiguous worker stalls.
