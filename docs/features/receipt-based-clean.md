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
| `feat.clean-require-receipt` | Require a manual `info` or `blocker` brief, clean worktree, and no live child or background task before closing a dispatched pane. | human, llm | cli, tui |
| `feat.clean-force-override` | Bypass receipt and uncommitted-work holds with `--force` while keeping focused, interactive, and overseer panes protected. | human, llm | cli |

## How to get to it

Run `agent-ops clean` from an orchestrator or operator terminal. `--include-done` is enabled by default.

## Driving it

1. Run `agent-ops clean --dry-run` to preview closable and skipped worker panes without modifying Herdr or session state.
2. For any dispatched worker pane (tracked in `dispatch-worktrees.json`, `dispatches/*.json`, `tokens.dispatch`, or `.worktrees/dispatch-*`), `clean` checks three conditions before closing a `done` or `idle` pane:
   - No visible background-work footer and no live non-MCP child command in `herdr pane process-info`.
   - For active build worktrees, a clean git worktree (`git status --porcelain --untracked-files=normal` is empty).
   - A manual `info` or `blocker` completion brief filed for that dispatch (auto-stop notices and `decision` briefs do not count).
3. Skipped panes are printed with explicit reasons (`missing completion receipt`, `uncommitted worktree changes`, `live background task or child process`, or `live run worktree`).
4. The same command also previews bounded cleanup of aged state, dead-PID tmp entries, and merged dispatch worktrees. Pass `--apply` to delete those items. See [Preview and apply bounded Agent Ops cleanup](deterministic-cleanup.md).
4. Pass `agent-ops clean --force` to close unfocused `done` or `idle` worker panes without waiting for a completion receipt or clean worktree.

## Gotchas

- Persistent MCP server helper processes launched directly or via known runtimes (`python`, `node`, `bun`, `deno`, `uv`, `npx`, `bwrap`, `bash`, `sh`, `env` without `-c`) matching MCP paths/binaries (`mcp`, `/mcp/`, `mcp.js`, `*-mcp`, `docgraph-host`, `mcp-server`, `modelcontextprotocol`) and defunct zombie child processes (empty `argv` and `cmdline`) are ignored when checking `herdr pane process-info` so done `agy`, `claude`, and `codex` panes with a valid completion receipt can still close. Inline `-c` commands, test files, and dev/test runners (`pytest`, `vitest`, `ruff`, `git`, `just`, etc.) are always treated as live child commands even when their arguments reference MCP paths.
- Claude's idle `← N agents` footer switcher indicator and transcript prose such as `44 shell tests` are not treated as active background jobs; real background footer indicators (`1 shell`, `1 shell still running`, `1 monitor`, `2 background tasks`, `1 background terminal running`) still hold the pane.
- `--force` never closes focused panes, interactive `int:*` tabs, or standing `oversee` / `<short>:ovr` desks.

## Verification

- Isolated unit and real-Git worktree replays passed in `plugin/tests/test_clean_receipt.py`, `plugin/tests/test_clean_hold.py`, and `plugin/tests/test_clean.py`.
