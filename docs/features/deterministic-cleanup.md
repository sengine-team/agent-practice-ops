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
2. Pass `--apply` to delete aged events, dispatches, ended runs, prompts, and garden logs. The same pass removes dead-PID temp entries under the shared Agent Ops tmp root and reaps merged, clean, inactive `dispatch/*` worktrees. `garden --apply` is an orchestrator command, so a dispatched worker is refused.
3. Pass `--host-sessions` to include the conservative host-session cleaner. It stays off unless that flag or `cleanup.host_sessions = true` is set. Recent session files stay. Aged project and session trees delete only `.jsonl`, `.log`, and `.cache` files.
4. Run `just clean` to preview. Run `just clean --apply` to apply. Both pass `--keep-done`, so done worker panes stay open. Session prune still follows the existing `clean` rules.
5. After installing Agent Ops, run `./install.sh --cleanup-timer` to link `agent-ops-cleanup.service` and `agent-ops-cleanup.timer`. Enable the timer yourself if you want the daily 04:40 pass. The cleanup timer stays separate from `agent-ops-tick.timer`. `./install.sh --uninstall --cleanup-timer` unlinks those managed units and a managed `timers.target.wants` link.

## Gotchas

`--dry-run` keeps the new cleanup in preview even when `--apply` is also passed. Live PIDs and unknown tmp names stay. Dirty, unmerged, or active dispatch worktrees are refused. An unreadable `dispatch-worktrees.json` also refuses reap. `agent-ops clean` remains an orchestrator command, so a dispatched worker cannot run it. Garden dry-run stays available to workers. Missing or invalid `host.toml` keeps portable defaults: 21-day state retention, 30-day host-session retention, and fast tmp from `TMPDIR`, then `XDG_RUNTIME_DIR`, then the OS temp directory. Dead-PID cleanup uses `AGENT_OPS_TMP_ROOT` when set, otherwise `/tmp/agent-ops` for the default state directory, otherwise `state/pane-tmp`. A `paths.fast_tmp` value in `host.toml` still wins as `fast_tmp/agent-ops`.

## Verification

- Isolated cleanup replays live in `plugin/tests/test_cleanup.py`.
- Installer linking without enabling the timer is covered by `tests/install-smoke.bash`.
- Receipt-based pane close remains in [Clean worker panes using completion receipts](receipt-based-clean.md).
