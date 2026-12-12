---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-12
actors: [human, llm]
surfaces: [cli]
---

# Preview and apply bounded Agent Ops cleanup

Keep aged Agent Ops state, dead temporary files, and merged dispatch worktrees from accumulating. Preview first, then apply with `--apply`.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-12
- **Read when:** running `agent-ops garden` or `agent-ops clean` for state, tmp, worktree, or host-session cleanup, or installing the cleanup timer.
- **Search terms:** agent-ops clean, garden cleanup, host.toml, --apply, dead PID, dispatch worktree, cleanup timer.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.preview-bounded-cleanup` | Preview aged state, dead-PID tmp entries, and dispatch worktree reaping from `garden` or `clean`. | human, llm | cli |
| `feat.apply-bounded-cleanup` | Apply that cleanup with `--apply`, refusing dirty, unmerged, or active worktrees. | human, llm | cli |
| `feat.host-session-retention` | Optionally preview or delete old host logs and caches under `~/.claude`, `~/.codex`, `~/.grok`, and `~/.gemini`. | human, llm | cli |
| `feat.cleanup-timer` | Link the cleanup-only user timer without enabling it. | human | cli |

## How to get to it

From an operator terminal, run `agent-ops garden` or `agent-ops clean`. From this checkout, `just clean` previews the same bounded cleanup. Optional local settings live in `${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml`.

## Driving it

1. Run `agent-ops garden` or `agent-ops clean`. Expect a cleanup line that reports a dry-run preview. Aged briefs, decisions, and handoffs still archive during a normal garden pass. Pane close and session prune still follow the existing `clean` rules.
2. Pass `--apply` to delete aged events, dispatches, ended runs, prompts, and garden logs, to remove dead-PID temp entries under the configured fast tmp `agent-ops` directory, and to reap merged, clean, inactive `dispatch/*` worktrees.
3. Pass `--host-sessions` to include the conservative host-session cleaner. It stays off unless that flag or `cleanup.host_sessions = true` is set. Recent session files stay.
4. Run `just clean` to preview. Run `just clean --apply` to apply.
5. After installing Agent Ops, run `./install.sh --cleanup-timer` to link `agent-ops-cleanup.service` and `agent-ops-cleanup.timer`. Enable the timer yourself if you want the daily 04:40 pass. The cleanup timer stays separate from `agent-ops-tick.timer`.

## Gotchas

`--dry-run` keeps the new cleanup in preview even when `--apply` is also passed. Live PIDs and unknown tmp names stay. Dirty, unmerged, or active dispatch worktrees are refused. `agent-ops clean` remains an orchestrator command, so a dispatched worker cannot run it. Garden dry-run stays available to workers. Missing or invalid `host.toml` keeps portable defaults: 21-day state retention, 30-day host-session retention, and fast tmp from `TMPDIR`, then `XDG_RUNTIME_DIR`, then the OS temp directory.

## Verification

- Isolated cleanup replays live in `plugin/tests/test_cleanup.py`.
- Installer linking without enabling the timer is covered by `tests/install-smoke.bash`.
- Receipt-based pane close remains in [Clean worker panes using completion receipts](receipt-based-clean.md).
