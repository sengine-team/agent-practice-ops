---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-13
actors: [human, llm]
surfaces: [cli, tui]
---

# Clean worker panes using completion receipts

Keep dispatched worker panes open across transient Herdr `done` states until a deterministic completion receipt exists, unless `--force` is passed.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-13
- **Read when:** running `agent-ops clean` on `<short>:ao` worker panes or diagnosing why a worker pane stayed open or closed.
- **Search terms:** agent-ops clean, completion receipt, transient done, --force, uncommitted worktree, live child process, clean_receipt.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.clean-require-receipt` | Require a manual `info` or `blocker` brief and no live child or background task before closing a dispatched pane; route dirty-cwd blocker briefs and deduped garden handoffs to the owning division lead (or `oversee` only when no division owns the repo) before closing dirty panes. | human, llm | cli, tui |
| `feat.clean-force-override` | Bypass receipt holds with `--force` while still reporting dirty cwds to their owning division lead and keeping working, focused, interactive, and overseer panes protected. | human, llm | cli |

## How to get to it

Run `agent-ops clean` from an orchestrator or operator terminal. `--include-done` is enabled by default.

## Driving it

1. Run `agent-ops clean --dry-run` to preview closable and skipped worker panes without modifying Herdr or session state.
2. For any dispatched worker pane (tracked in `dispatch-worktrees.json`, `dispatches/*.json`, `tokens.dispatch`, or `.worktrees/dispatch-*`), `clean` checks two conditions before closing a `done` or `idle` pane:
   - No visible background-work footer and no live non-MCP child command in `herdr pane process-info`.
   - A manual `info` or `blocker` completion brief filed for that dispatch (auto-stop notices and `decision` briefs do not count). Unbriefed active dispatch worktrees with unsaved edits are still nudged once after `--nudge-grace` (default `30m`).
3. Idle or `done` worker panes cleared to close whose `cwd` (dispatch worktree, run worktree, or main checkout) has uncommitted tracked changes (`git status --short --untracked-files=no` non-empty) ARE closed. Before closing any dirty pane, `clean` uses the shared `agent_ops.dirty_report` helper to group unique dirty cwds by owning division (`oversee` only for repos with no division) and file one matching `--division <division> --severity blocker` brief plus one deduped `"Garden: dirty checkouts"` handoff (`--receipt clean-dirty-<division>-<cwd-hash>`) per division listing each cwd's `panes`, `division`, `repo`, `cwd`, `branch`, `git status --short` summary, and `diffstat` so the division lead can dispatch a `--mode garden` worker to commit, integrate, or discard. `clean` never discards, stashes, resets, commits, or deletes files; closing the pane leaves all edits intact on disk. Duplicate `cwd` paths are deduped within a sweep, by stable handoff receipt, and while an open dirty-pane blocker brief already covers them.
4. Skipped panes are printed with explicit reasons (`missing completion receipt`, `live background task or child process`, or `live run worktree`).
5. The same command also previews bounded cleanup of aged state, dead-PID tmp entries, and merged dispatch worktrees. Pass `--apply` to delete those items. See [Preview and apply bounded Agent Ops cleanup](deterministic-cleanup.md).
6. Pass `agent-ops clean --force` to close unfocused `done` or `idle` worker panes without waiting for a completion receipt. Dirty cwds are still reported to their owning division lead (or `oversee` if unaffiliated) before closing.

## Gotchas

- Persistent MCP server helper processes launched directly or via known runtimes (`python`, `node`, `bun`, `deno`, `uv`, `npx`, `bwrap`, `bash`, `sh`, `env` without `-c`) matching MCP paths/binaries (`mcp`, `/mcp/`, `mcp.js`, `*-mcp`, `docgraph-host`, `mcp-server`, `modelcontextprotocol`) and defunct zombie child processes (empty `argv` and `cmdline`) are ignored when checking `herdr pane process-info` so done `agy`, `claude`, and `codex` panes with a valid completion receipt can still close. Inline `-c` commands, test files, and dev/test runners (`pytest`, `vitest`, `ruff`, `git`, `just`, etc.) are always treated as live child commands even when their arguments reference MCP paths.
- Claude's idle `← N agents` footer switcher indicator and transcript prose such as `44 shell tests` are not treated as active background jobs; real background footer indicators (`1 shell`, `1 shell still running`, `1 monitor`, `2 background tasks`, `1 background terminal running`) still hold the pane.
- `clean` (including `--force`) never closes `working` panes, focused panes, interactive `int:*` tabs, or standing `oversee` / `<short>:ovr` desks.
- `--dry-run` previews which panes would close and which dirty cwds would be reported without closing panes, filing briefs, or queueing handoffs.

## Verification

- Isolated unit and real-Git worktree replays passed in `plugin/tests/test_clean_receipt.py`, `plugin/tests/test_clean_hold.py`, and `plugin/tests/test_clean.py`.
