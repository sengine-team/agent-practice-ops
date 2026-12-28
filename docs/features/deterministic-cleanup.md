---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-28
actors: [human, llm]
surfaces: [cli]
---

# Preview and apply bounded Agent Ops cleanup

Keep aged Agent Ops state, dead temporary files, and merged dispatch worktrees from accumulating. Preview first, then
apply with `--apply`.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-28
- **Read when:** running `agent-ops garden` or `agent-ops clean` for state, tmp, worktree, or host-session cleanup, or
  installing the cleanup timer.
- **Search terms:** agent-ops clean, garden cleanup, host.toml, --apply, dead PID, dispatch worktree, cleanup timer.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.preview-bounded-cleanup` | Preview aged state, dead-PID tmp entries, and dispatch worktree reaping from `garden` or `clean`. | human, llm | cli |
| `feat.apply-bounded-cleanup` | Apply that cleanup with `--apply`, refusing dirty, unmerged, or active worktrees. | human, llm | cli |
| `feat.host-session-retention` | Optionally preview or delete old host logs and caches under `~/.claude`, `~/.codex`, `~/.grok`, and `~/.gemini`. | human, llm | cli |
| `feat.cleanup-timer` | Install or roll back the two cleanup timers. | human | cli |

## How to get to it

From an operator terminal, run `agent-ops garden` or `agent-ops clean`. From this checkout, `just clean` previews the
same bounded cleanup. Optional local settings live in `${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml`.

## Driving it

1. Run `agent-ops garden` or `agent-ops clean --dry-run`. Expect a cleanup line that reports a dry-run preview. Aged
   briefs, decisions, and handoffs still archive during a normal garden pass. Pane close and session prune still follow
   the existing `clean` rules.
2. Run `agent-ops clean` (without `--dry-run`, as invoked every 5 minutes by `agent-ops-reap-panes` and every 30 seconds
   by `agent-ops-tick`) to reap clean, merged, inactive `dispatch-*` and ended `run-*` worktrees whose pane is gone,
   prune their merged branches under `git-cleanup` guards, and route kept dirty or unmerged worktrees to each owning
   division lead with one deduped `"Garden: dirty checkouts"` handoff (`--receipt clean-dirty-<division>-<cwd-hash>`)
   plus a matching division `blocker` brief (falling back to `oversee` only for repos with no division). Pass `--apply`
   to also delete aged events, dispatches, ended runs, prompts, plugin-scope settings files, garden logs, and dead-PID
   temp entries. `garden --apply` is an orchestrator command, so a dispatched worker is refused.
3. Pass `--host-sessions` to include the conservative host-session cleaner. It stays off unless that flag or
   `cleanup.host_sessions = true` is set. Recent session files stay. Aged project and session trees delete only
   `.jsonl`, `.log`, and `.cache` files.
4. Run `just clean` to preview. Run `just clean --apply` to apply. Both pass `--keep-done`, so done worker panes stay
   open. Session prune still follows the existing `clean` rules.
5. Run `./install.sh --systemd` to install the workshop cleanup timers, or use `--cleanup-timer` to refresh them
   after installing Agent Ops. The light timer runs `host-clean --light --apply` every five minutes. The deep timer
   runs host-session, worktree, and scratch cleanup every thirty minutes. Both skip a run while the other holds the
   cleanup lock or a machine update holds the update lock. The separate pane-reap and weekly host-cleanup timers keep
   their schedules.

The installer stops the daily 04:40 timer and masks it before starting either replacement. If the daily cleanup is
running, wait for it to finish and retry the install. The installer keeps the daily service, its drop-ins, and its
enablement links. It also keeps the original timer and its prior active state for rollback. An active workshop starts
both new timers. An independently enabled daily timer passes its enablement on to both replacements.

To roll back, use the new installer with `--host none --systemd --revision <previous-commit>`. The installer stops
the two timers, removes their unit files, and restores the daily timer and its prior activity. If a cleanup service is
running, wait for it to finish and retry. Use `./install.sh --uninstall --cleanup-timer` to remove the two tiers and
restore the saved daily timer without changing the installed CLI revision.

When forced branch removal needs an archive, cleanup verifies the archive ref against
the exact branch tip before deleting the branch. A ref under
`refs/archive/cleanup/<branch>/<commit>` counts as archive evidence only when it points
directly to that commit and the branch matches a cleanup record.

## Gotchas

Successful cleanup records `reaped` for an active or conflicted dispatch when
it removes its worktree or prunes its merged leftover branch. Integration records `merged`. A remote
return that saves work for manual review or returns with no commits records
`returned` if a local dispatch record exists.

`--dry-run` keeps all cleanup in preview (no deletions, handoffs, or dirty-worktree briefs) even when `--apply` is also
passed. Live PIDs, live Herdr panes, live runs, freshly launched dispatches, locked or detached worktrees, and unknown
tmp names stay. Dirty or unmerged worktrees are never stashed, reset, committed, or deleted by `clean`; per sweep they
are grouped by owning division (with `oversee` used only for repos without a division) and reported via one deduped
`"Garden: dirty checkouts"` handoff (`--receipt clean-dirty-<division>-<cwd-hash>`) plus a matching division `blocker`
brief listing division, repo, worktree path, branch, status summary, diffstat, and unmerged commit count so the division
lead can dispatch a `--mode garden` worker. An unreadable `dispatch-worktrees.json` refuses reap, and when Herdr is
unreachable worktree reaping fails closed without deleting worktrees, pruning branches, or modifying open dirty briefs.
Clean, unmerged `status=active` build dispatches awaiting `tick-dispatches` integration are kept without filing dirty
reports. A worktree whose folder (`run-<id>-...`) or branch (`run/<id>/...`) names a live run is kept and never
reported. A report the lead resolved is not filed again for an unchanged item when another brief cites that report's id
as the evidence for closing it. The item is reported again once its line changes, for example a new commit or new edits.
`agent-ops clean` remains an orchestrator command, so a dispatched worker cannot run it. Garden dry-run stays available
to workers. Missing or invalid `host.toml` keeps portable defaults: 21-day state retention, 30-day host-session
retention, and fast tmp from `TMPDIR`, then `XDG_RUNTIME_DIR`, then the OS temp directory. Dead-PID cleanup uses
`AGENT_OPS_TMP_ROOT` when set, otherwise `/tmp/agent-ops` for the default state directory, otherwise `state/pane-tmp`. A
`paths.fast_tmp` value in `host.toml` still wins as `fast_tmp/agent-ops`.

Five minutes after a finished worker pane's agent is gone, `clean` reaps panes that were held for a dirty worktree,
unmerged commits, or unverified ancestry. A branch that is patch-equivalent to the integration branch counts as merged.
Otherwise `clean` saves the dirty snapshot or branch tip under `refs/archive/dispatch/`, removes the worktree, and
notifies the division lead with the ref. It also terminates orphaned process groups left in the pane session after the
agent exits, then closes the pane.

Cleanup keeps managed worktrees covered by an open dispatch or branch merge hold and skips their dirty-checkout reports.
If the hold store is unreadable, the worktree sweep stops before reaping or updating reports.

## Verification

- Isolated cleanup replays live in `plugin/tests/test_cleanup.py`, `plugin/tests/test_cleanup_worktrees.py`, and
  `plugin/tests/test_clean_stale_reap.py`.
- Installer smoke tests cover the daily timer migration, refusal while cleanup is running, and rollback.
- Receipt-based pane close remains in [Clean worker panes using completion receipts](receipt-based-clean.md).
