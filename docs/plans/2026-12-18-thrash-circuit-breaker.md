---
kind: plan
status: draft
created: 2026-12-18
last_verified: 2026-12-18
---

# Pause runs that thrash without merging

Add a circuit breaker to `agent-ops tick` that pauses a run when it keeps starting sessions but merges nothing, or when the same need or hook denial repeats. On trip it pauses the run, files one `blocker` brief and wakes the owning division lead. Detection reads only the run ledger, so it is deterministic and replayable in tests. This plan is the design only; implementation is a separate dispatch.

## Agent Index

- **Kind:** plan
- **Status:** draft
- **Read when:** implementing or changing thrash detection, the automatic run pause on thrash, the thrash blocker brief, or the `hook-deny` ledger entry.
- **Search terms:** thrash circuit breaker, thrash detection, session churn, zero merges, repeated need, hook-deny signature, config_writes loop, dirty worktree loop, pre-commit-update, run pause, blocker brief, skeleton stall.

## The incident this prevents

se-llm run `r-20261218-1104-f096` started 127 sessions and merged 0 of 5 units. Workers logged 38 identical `need` entries. `pre-commit-update` had rewritten `.pre-commit-config.yaml` in the unit worktree. That file is protected by `agent-ops-guard.toml`, so every later Bash call, including `git restore`, was denied with the `config_writes` text. The owning lead, `std-ebooks:ovr`, was idle, and nothing told it. The tick kept respawning workers into the same denial.

Nothing in Agent Ops today counts sessions against merges or notices a repeated denial. The per-session stall rules in `decide.py` (`no-progress`, `repeat-call`, `ping-pong`, bridged to the ledger by `hook.log_stall` at `hook.py:590`) pause one session, but a fresh session starts clean and repeats the loop.

## What exists today

File evidence was read at master `090c9ad`.

- **Tick.** `dispatch.tick` (`plugin/scripts/agent_ops/dispatch.py:223`) runs `_tick_locked` under `dispatch_lock.tick_lock`. After claims and spawns it calls `skeleton_stall.handle_tick` (`dispatch.py:195`) and then `dispatch_wake.evaluate_wake`. `_tick_locked` returns early when `units.plan_state(...).held` is set (`dispatch.py:211`).
- **Ledger.** `ledger.append(folder, kind, now, **fields)` writes `ledger.jsonl` in the run's units folder (`ledger.py:23`). Kinds the breaker reads: `spawn` and `spawn-resumed` (`spawn.py:433,665`), `merged` (`ledger.MERGED`, also written by `reconcile.py:172`), `need` with `session`, `unit` and `text` (`cli_parallel.py:457`), `blocked` (`units_lifecycle.py:169`) and `stall` with `rule` and `reason` (`hook.py:605`).
- **Hook denials are not in the ledger.** `scope_gate._deny` (`scope_gate.py:77`) renders a PreToolUse deny and records nothing. The config denial text comes from `scope_gate._config_text` (`scope_gate.py:305`). The dirty-path denial comes from `_dirty_scope_reply` (`scope_gate.py:310`).
- **Skeleton-stall pattern.** `skeleton_stall.py` detects a stall from units plus ledger, fingerprints it into a wake key `tick:<run>:skeleton-stall:<fp>`, skips a key already delivered (`handoffs.find_handoff(wake.receipt_id(...))`), resolves the lead with `herdr_launch.leader_for_repo` and wakes it with `wake.wake_agent(..., WakeOptions(key, pointer=True, realert=True))`. Tests are in `plugin/tests/test_skeleton_stall.py`.
- **Run pause.** `preempt._pause_single_run` (`preempt.py:75`) sets a `running` run to `paused` under `runs.locked_run`, sets `paused_reason` and `paused_at` on every bound session, and logs `preempt-pause`. The hook denies tools in a paused run (`hook._held_text`, `hook.py:321`). `agent-ops resume` (`cli._resume_run`, `cli.py:345`) clears it; `RESUMABLE` is `{"paused", "draining"}` (`cli.py:81`).
- **Briefs.** `briefs.add_brief(BriefInput, reuse_open=True)` (`briefs.py:57`) files a brief and returns an identical open one instead of a duplicate. A `blocker` brief wakes the desk when `notify` is set.

## Detection rules

The breaker runs once per tick, after `skeleton_stall.handle_tick`, and only for a run whose status is `running`. It reads the ledger once and evaluates three rules over a sliding window. A rule trips only on ledger facts, never on pane text or timing alone.

The window starts at the later of the run's last `merged` entry and its last `thrash-resume` entry, so a merge or an owner resume resets every count.

| Rule | Trips when, inside the window | Default |
|---|---|---|
| `session-churn` | `spawn` plus `spawn-resumed` entries ≥ `thrash_sessions`, and zero `merged` entries | 12 |
| `repeat-need` | one `(unit, normalized text)` pair appears in `need` entries ≥ `thrash_repeats` times | 5 |
| `repeat-deny` | one `(unit, signature)` pair appears in `hook-deny` entries from ≥ `thrash_sessions_denied` distinct sessions | 3 |

Normalizing need text lowercases it, collapses whitespace, and replaces hex runs of 7 or more characters, absolute paths under the worktree, and integers with fixed tokens. Two needs that differ only in a SHA or a line number then count as the same.

`repeat-deny` counts distinct sessions, not calls. One session retrying a denied call is already covered by the `repeat-call` stall rule. The incident shape is many sessions each hitting the same denial.

Against the incident, `session-churn` trips at session 12 instead of 127, and `repeat-need` trips at the fifth identical need instead of the 38th.

The three thresholds are new optional keys in the plan's run policy: `thrash_sessions`, `thrash_repeats`, `thrash_sessions_denied`. They parse in `run_policy.parse_run_policy` (`run_policy.py:94`) with `_parse_pos_int`, round-trip through `to_dict` and `from_dict`, and default to the values above when absent. `thrash_sessions = 0` disables the breaker for that run, for an owner who wants a deliberately long run.

## The hook-deny ledger entry

`repeat-deny` needs denials in the ledger. Add one helper in `scope_gate.py`, `_deny_logged(call, text, scope, session_id, now)`, that appends a `hook-deny` entry and then calls `_deny`. Only the two worktree denials use it: the dirty-path reply in `_dirty_scope_reply` and the config refusal in `_scope_reply`. Other denials, such as plan-gate and isolation, stay unlogged because they are not unit loops.

The entry carries `unit`, `session`, and `signature`. The signature is `sha256` of the denial kind (`config` or `dirty`) plus the sorted protected paths, truncated to 16 hex digits. It never includes the command, so `git restore x` and `git checkout -- x` produce the same signature.

To keep the ledger small, the helper writes at most one `hook-deny` entry per `(session, signature)`. It remembers the last logged signature in a new `SessionState.last_deny_signature` field, persisted like `out_of_scope` in `runs.py`.

## Trip action

On the first tick that trips a rule, the breaker does four things in order. Each step is idempotent, so a crash between steps is finished by the next tick.

1. **Ledger record.** Append `thrash-trip` with `rule`, `window_start`, `sessions`, `merged=0`, and the matching `unit`, `text` or `signature`. A later tick that sees a `thrash-trip` after the window start does not trip again.
2. **Pause the run.** Call a new public `preempt.pause_run(run_id, reason, now)`, a thin wrapper over `_pause_single_run`, with reason `thrash: <rule> ...`. Live workers are denied at their next tool call and stop. The tick skips paused runs, so no new sessions start.
3. **Blocker brief.** `briefs.add_brief(..., reuse_open=True)` with severity `blocker`, the run's division from `division_pause.run_division`, `repo` and `run_id` set, title `thrash: <run title> paused (<rule>)`, and a summary with the counts, the repeated need text or the protected paths, and the resume command `agent-ops resume <run>`. `notify=True` wakes the desk.
4. **Wake the lead.** Reuse `skeleton_stall`'s delivery path with key `tick:<run>:thrash:<fp>`, where `fp` hashes the rule and the window start. This reaches the lead even when its desk is idle, as `std-ebooks:ovr` was.

`agent-ops resume <run>` appends `thrash-resume` before setting the run back to `running`, which resets the window. If the cause is not fixed, the breaker trips again after another full window, which bounds the waste at one window per resume.

## Module ownership and Sprawl scope

Extract the delivery code shared with skeleton stall instead of copying it.

- **New module `agent_ops.thrash`** at `plugin/scripts/agent_ops/thrash.py`, tests at `plugin/tests/test_thrash.py`. It owns the three rules, need normalization, the trip fingerprint and the trip sequence. Pure detection, `detect(entries, policy) -> Trip | None`, takes ledger entries and returns a value, with no I/O. Budget 450 lines, source plus tests. `may_import`: `agent_ops.tools`, `agent_ops.units`, `agent_ops.wake`, `agent_ops.handoffs`, `agent_ops.herdr_launch`, `agent_ops.divisions` (for briefs and `division_pause`), `agent_ops.preempt`, `agent_ops.skeleton_stall`. Consumers: `agent_ops.workers`.
- **`agent_ops.skeleton_stall`.** Rename `_deliver_stall`'s wake half to a public `deliver_lead_wake(req, key, msg, log_kind, fields, log_event) -> bool`. Skeleton stall keeps its behavior. Add `agent_ops.thrash` to its consumers.
- **`agent_ops.workers`** (`dispatch.py`). Call `thrash.handle_tick` after `skeleton_stall.handle_tick` in the tick body. About 8 lines.
- **`agent_ops.units`** (`run_policy.py`). Three optional integer keys. About 20 lines.
- **`agent_ops.hook`** (`scope_gate.py`) and **`agent_ops.base`** (`runs.py`). The `hook-deny` helper and the session field. About 30 lines.
- **`agent_ops.preempt`.** Public `pause_run`. About 6 lines. Add `agent_ops.thrash` to its consumers.
- **`cli.py`** (`agent_ops.cli`). `thrash-resume` ledger entry in `_resume_run`. About 8 lines.

New edges: `thrash -> preempt`, `thrash -> skeleton_stall`, `thrash -> divisions`, `thrash -> handoffs`, `thrash -> herdr_launch`, `thrash -> wake`, `workers -> thrash`. The implementing dispatch must check them with `agent-practice-sprawl` before writing code and file a `decision` brief for the new module grant and any edge the lead must approve. If `thrash -> preempt` is refused, the fallback is moving `_pause_single_run` into `agent_ops.base` beside `runs.locked_run`, which both modules already import.

## Regression tests

All tests build a ledger in a temp repo with the `_dispatch_helpers` fixtures that `test_skeleton_stall.py` uses. No test starts a real agent.

1. **Incident replay.** 12 `spawn` entries, zero `merged`: `detect` returns `session-churn`. 11 entries: no trip.
2. **Merge resets.** 20 spawns, one `merged` after spawn 15, 5 more spawns: no trip.
3. **Repeat need.** Five `need` entries for unit `u2` whose texts differ only in a SHA and a line number: trips `repeat-need`. Four: no trip. Five spread over two units: no trip.
4. **Repeat deny.** Three sessions each log one `hook-deny` with the same signature: trips. One session logging three: no trip.
5. **Hook writes one entry per signature.** Drive `scope_gate` with a worktree whose `.pre-commit-config.yaml` is protected and modified. Two denied Bash calls in one session, `git restore .pre-commit-config.yaml` and `git status`, write one `hook-deny` entry with signature kind `config`.
6. **Trip action end to end.** A tripping ledger plus a `running` run: after one `dispatch.tick`, the run is `paused`, the ledger holds one `thrash-trip`, one open `blocker` brief exists for the division, and one wake is queued for the lead. A second tick changes nothing.
7. **Crash between steps.** Ledger already has `thrash-trip` but the run is still `running`: the next tick pauses it and files the brief without a second `thrash-trip`.
8. **Resume resets.** After `agent-ops resume`, a `thrash-resume` entry exists and the same ledger no longer trips until a new window fills.
9. **Policy.** `thrash_sessions = 0` never trips. Non-integer or negative values fail plan parsing with the existing `_bad` message.
10. **Skeleton stall unchanged.** Existing `test_skeleton_stall.py` passes untouched after the delivery extraction.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation budget is one new module, no service, no wire format, no new layer, and about 520 lines: 160 detection and trip action in `thrash.py`, 30 hook-deny logging, 20 run policy, 40 call sites and the delivery extraction, and 270 tests. The new ledger kinds reuse the existing `ledger.jsonl` entry shape.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Design only; `agent_ops.thrash` is budgeted for implementation in the prose above. |
| New external services or daemons | 0 | 0 | 0 | The breaker runs inside the existing tick. |
| New protocols or wire formats | 0 | 0 | 0 | `hook-deny`, `thrash-trip` and `thrash-resume` reuse the ledger entry shape. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Detection is one pure function; delivery reuses skeleton stall's. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: the breaker counts entries in Agent Ops' own ledger and reuses its pause, brief and wake paths. A circuit-breaker library such as pybreaker wraps calls in one process and cannot see sessions across a run.

## Out of scope

The likely root cause of the incident is a separate fix, filed as its own handoff. `ScopeGate.restoring` (`scope_gate.py:228`) allows a config restore only when the path is already in `session.out_of_scope`. A file dirtied by a git hook, not by a shell call the hook saw, is never added there, so `git restore` of it is denied too. That needs verification against the incident worktree before any change.

The breaker does not kill panes, delete worktrees or revert files. It only pauses and reports. The lead decides the fix.
