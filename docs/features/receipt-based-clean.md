---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-20
actors: [human, llm]
surfaces: [cli, tui]
---

# Clean worker panes using completion receipts

Keep worker panes open while their footer shows background work or their dispatch worktree record is active. Dispatched panes also require a completion receipt. `--force` overrides these holds.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-20
- **Read when:** running `agent-ops clean` on `<short>:ao` worker panes or diagnosing why a worker pane stayed open or closed.
- **Search terms:** agent-ops clean, completion receipt, transient done, --force, uncommitted worktree, live child process, clean_receipt, waiting on lead, waiting on merge, never merge, clean_wait, synthetic receipt, refs/archive.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.clean-require-receipt` | Require a manual `info` or `blocker` brief and no live child or background task before closing a dispatched pane; route dirty-cwd blocker briefs and deduped garden handoffs to the owning division lead (or `oversee` only when no division owns the repo) before closing dirty panes. | human, llm | cli, tui |
| `feat.clean-hold-waiting-worker` | Close finished (`done`/`exited`/`stopped`) `:ao` panes whose worktree is clean even while waiting on the lead or a merge, keeping the branch, worktree, and dispatch record tracked on disk; keep `idle` waiting panes and dirty uncommitted worktrees open. | human, llm | cli |
| `feat.clean-held-stop-notice` | File an end-of-turn notice that the Stop hook held for background work, once the worker is idle with nothing running, its pane is gone, or six quiet hours have passed. | human, llm | cli |
| `feat.clean-synthetic-receipt` | File a `blocker` brief as the receipt for an unbriefed `done` or `idle` dispatch pane that stays quiet past 2h, archive its uncommitted work to `refs/archive/dispatch/<id>/wip`, and close the pane. | human, llm | cli |
| `feat.clean-force-override` | Bypass receipt holds with `--force` while still reporting dirty cwds to their owning division lead and keeping working, interactive, and overseer panes protected. Focused `ao-*` workers use those same holds. | human, llm | cli |

## How to get to it

Run `agent-ops clean` from an orchestrator or operator terminal. `--include-done` is enabled by default.

## Driving it

1. Run `agent-ops clean --dry-run` to preview closable and skipped worker panes without modifying Herdr or session state.
2. Before closing an eligible `done` or `idle` worker pane, `clean` reads its footer for background work. If it can identify the dispatch through a worktree, launch record, or dispatch token, it also checks for live non-MCP children and a manual `info` or `blocker` brief. Auto-stop notices and `decision` briefs do not count as completion receipts. Unbriefed active dispatch worktrees with unsaved edits are still nudged once after `--nudge-grace` (default `30m`).

   On an offload host, cleanup can identify a dispatch from its `dispatch-d-…` worktree path even when the launch record is on the dispatching host. Each sweep checks the completion briefs available on the host running it.

   Finished (`done`, `exited`, or `stopped`) `:ao` panes whose worktree is clean (no uncommitted changes, or already removed on disk) close once briefed (or `exited`/`stopped`) even when waiting on the lead (open `blocker`/`decision` brief) or waiting on a merge (unmerged branch commits), keeping the git branch, worktree, and dispatch record tracked on disk. Unbriefed `done` panes, panes with live background tasks or child processes, `working` panes, dirty uncommitted active/waiting worktrees (`uncommitted worktree changes`), and `idle` panes waiting on the lead or a merge still stay open. For `idle` panes, once briefed or inactive, `clean` holds the pane in two cases:
   - The dispatch has an open `blocker` or `decision` brief, such as a gate failure waiting on a Sprawl grant or a merge-conflict brief. The pane is skipped as `waiting on lead: open brief <id>`.
   - The dispatch branch has commits that the main checkout's `HEAD` lacks (`git merge-base --is-ancestor` exits 1), and no open merge hold keyed by the dispatch ID or branch has `never merge` in its reason. The pane is skipped as `waiting on merge: unmerged commits on <branch>`.

   An `idle` pane with an active dispatch worktree record stays open even after the wait clears; an inactive waiting `idle` pane that stays quiet for 24 hours can close with `held past the 24h limit` in the close line and an `info` brief titled `clean: closed waiting worker pane <pane>` to the dispatch's division. Zero-commit `active` worktrees with an open `blocker` or `decision` brief stay tracked on disk when their finished pane closes. All subprocesses under `clean` use bounded timeouts (10s overall, 8s remote Herdr/`peer-ssh` with fast-fail per timed-out remote host), remote machines sweep concurrently, and per-pane tmp cleanup caches Herdr, process, and socket scans per sweep.
3. `clean` closes idle or `done` worker panes even when their `cwd` (dispatch worktree, run worktree, or main checkout) has uncommitted changes. A checkout counts as dirty when `git status --porcelain --untracked-files=normal` lists anything outside `__pycache__`, including untracked files, or when its status cannot be read. All inspection is read-only and passes `--no-optional-locks`. Before closing, `clean` sends the dirty local cwds through the same `agent_ops.dirty_report` module that cleanup uses for kept worktrees. It groups unique checkouts by owning division, using `oversee` only for repos with no division. For each division it files one `"Garden: dirty checkouts"` handoff (`--receipt clean-dirty-<division>-<cwd-hash>`) and one matching `blocker` brief with run ID `clean:dirty-panes`. Each line lists division, repo, checkout path, branch, status summary, diffstat, and unmerged commit count, so the division lead can dispatch a `--mode garden` worker to commit, integrate, or discard. `clean` never discards, stashes, resets, commits, or deletes files; the edits stay on disk. A checkout is reported once per sweep, however many panes point into it. It is skipped while any open dirty blocker, from panes or from cleanup, already lists it. Pane briefs are never resolved automatically. After the lead resolves the brief and completes the handoff, a later dirty pane queues a fresh handoff. The exception is a checkout whose report line is unchanged since a resolved report that another brief cites as the evidence for closing it. If filing a report fails, every dirty pane in that sweep stays open. Remote offload panes are never reported, because their cwds are not on this host. Instead, before closing a remote pane whose cwd is a worktree (`/.worktrees/`, `/dispatch-`, or under the host's `workspace_root`), `clean` runs a read-only `git --no-optional-locks status --porcelain` through `peer-ssh` to the host's `ssh_host`. `peer-ssh` only rides this machine's existing SSH master, so the check never asks for a security-key touch. It holds the pane as `uncommitted worktree changes` when that worktree is dirty, when `peer-ssh` fails, including when this machine holds no master to the host, or when the host has no `ssh_host`. `--force` skips this hold. Remote panes in a live run's worktree are held too.
4. Skipped panes are printed with explicit reasons (`missing completion receipt`, `live background task or child process`, `live run worktree`, `uncommitted worktree changes`, `active dispatch`, `waiting on lead: ...`, or `waiting on merge: ...`). Finished (`done`, `exited`, or `stopped`) worker panes in a live run's unit worktree close immediately once that unit is merged (verified on the integration or external target branch) or completed as a read-only unit (`consult`, `research`, `review`, or `garden` with a matching passing `done.json` record), provided the worktree has no unmerged commits and no uncommitted changes. Superseded respawn panes in a unit worktree also close when a newer pane is running for that unit. Active, blocked, unmerged, dirty, remote, and integrator (`run-<id>-integration`) live run worktrees stay held until the run ends or `--force` is passed.
5. The same command also previews bounded cleanup of aged state, dead-PID tmp entries, and merged dispatch worktrees. Pass `--apply` to delete those items. See [Preview and apply bounded Agent Ops cleanup](deterministic-cleanup.md).
6. Each sweep also rechecks end-of-turn notices held in `stop-held.json`. The Stop hook holds the automatic `Dispatched worker ended a turn` notice when a dispatched worker ends a turn while background work is still running. Claude's transcript shows that work as background shells, Monitors or async agents with no final `<task-notification>`. Any host's pane footer can also show it. `clean` files a held notice when the pane is gone or its agent has `exited` or `stopped`. It also files when the agent is not `working` and shows no background footer, live child or live transcript task, or when six hours pass without another held turn end. A `working` agent is never filed: its next Stop decides. It drops the hold without a notice once the worker files any brief for the dispatch. `--dry-run` prints `would file held stop notice for <dispatch>` and changes nothing.
7. A dispatched worker that ends without a completion brief no longer stays open indefinitely. When a `done` or `idle` pane still lacks a receipt 2h after `clean` first saw it quiet, and it shows no background work or live child, `clean` closes it with a synthetic receipt. The 2h clock restarts whenever the pane's Herdr `state_change_seq` changes, so renewed activity buys a fresh grace; the idle grace keeps its first start. If the active dispatch worktree has uncommitted changes, `clean` first snapshots them from a copy of the real index: `refs/archive/dispatch/<id>/index` holds exactly the staged bytes and `refs/archive/dispatch/<id>/wip` holds the full worktree, untracked files included, on top of them. The worktree, its index, and its branch stay untouched. If the snapshot fails, the pane stays open and the error is reported. Only after `herdr pane close` succeeds does `clean` file a `blocker` brief titled `clean: no completion receipt from <id>` to the dispatch's division, naming the branch, worktree, and archive refs and stating that no gate result was reported; a failed close files nothing and keeps the clock. The blocker holds the merge until the lead resolves it. Dirty worktrees are still reported to the division lead through the normal close path. The close line reads `missing completion receipt past 2h; synthetic receipt <brief id>`. `--dry-run` shows the close and writes nothing. Remote offload panes stay held for a completion receipt. A local orphan pane with no bound dispatch
   launch record can close after 45 minutes of quiet under the missing-receipt hold. This path has
   no dispatch to receive a synthetic blocker or worktree snapshot.
8. Pass `agent-ops clean --force` to close `done` or `idle` worker panes, including focused `ao-*` workers, without waiting for a completion receipt. Dirty cwds are still reported to their owning division lead (or `oversee` if unaffiliated) before closing.

`clean` asks an idle worker to commit with a `Commit uncommitted worker changes` message receipt. That reminder is
spent once its dispatch record is `merged` or `reaped`, the repository still resolves, and the worktree's parent
directory can be read and no longer holds the worktree. `agent-ops message check-stale` and `deliver-held` then
expire an undelivered receipt, so it is not retried or escalated. A leader brief already filed for it stays open.
An inbox reminder queued by an older version is dropped from handoff listings, and pruning can archive it. Garden
also stops counting that one for a `merged` dispatch whose checkout Git reports as unchanged. A missing repository,
an unreadable directory or any other record state keeps the reminder.

## Gotchas

- Persistent MCP server helper processes launched directly or via known runtimes (`python`, `node`, `bun`, `deno`, `uv`, `npx`, `bwrap`, `bash`, `sh`, `env` without `-c`) matching MCP paths/binaries (`mcp`, `/mcp/`, `mcp.js`, `*-mcp`, `docgraph-host`, `mcp-server`, `modelcontextprotocol`) and defunct zombie child processes (empty `argv` and `cmdline`) are ignored when checking `herdr pane process-info` so done `agy`, `claude`, and `codex` panes with a valid completion receipt can still close. Inline `-c` commands, test files, and dev/test runners (`pytest`, `vitest`, `ruff`, `git`, `just`, etc.) are always treated as live child commands even when their arguments reference MCP paths.
- Claude's idle `← N agents` footer switcher indicator and transcript prose such as `44 shell tests` are not treated as active background jobs; real background footer indicators (`1 shell`, `1 shell still running`, `1 monitor`, `2 background tasks`, `1 background terminal running`, Antigravity's `1 task(s) · /tasks`) still hold the pane and defer the automatic end-of-turn notice.
- `clean` (including `--force`) never closes `working` panes, the cleaner's own pane, interactive `int:*` tabs, or standing `oversee` / `<short>:ovr` desks. Focus does not protect an `ao-*` worker.
- An `unknown` pane is judged like `idle` when its worktree directory is gone or its dispatch record is `merged`, `reaped`, or `failed`. The idle grace clock keeps the first `since` while the pane stays idle. Paths under `__pycache__` are not uncommitted work in holds, remote checks, or dirty reports.
- `--dry-run` previews which panes would close and which dirty cwds would be reported without closing panes, filing briefs, or queueing handoffs.

## Verification

- Isolated unit and real-Git worktree replays passed in `plugin/tests/test_clean_receipt.py`, `plugin/tests/test_clean_hold.py`, and `plugin/tests/test_clean.py`.
- `plugin/tests/test_clean_hold.py` replays the three panes closed on 2026-12-14 (bug b-20261214-0351-55e1) with real `git worktree` branches: a gate-fail blocker, a merge-conflict blocker on a `conflict` record, and an unmerged gate pass. It covers the 24-hour expiry and its brief, and each way the wait clears.
- `plugin/tests/test_stop_defer.py` replays the three false notices of 2026-12-13 (a Monitor on a 17 GB download, a background reviewer agent, and the `Waiting for 1 background agent to finish` footer) and Antigravity's `1 task(s) · /tasks` background-task footer while Herdr reports `done` (b-20261214-0556-06b1). It also covers the real stop that still files a notice, and each recheck outcome.
