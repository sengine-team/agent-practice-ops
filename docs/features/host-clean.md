---
kind: feature
status: active
date: 2026-12-13
last_verified: 2026-12-13
actors: [human, llm]
surfaces: [cli]
---

# Clean one host from that host

`agent-ops host-clean` cleans only the machine it runs on. It needs no peers, no SSH, and no state from main. It removes this host's merged offload workspaces and their branches, prunes stale worktree records and merged leftover `dispatch/*` branches in its warm clones, and closes agentless panes left in a removable or deleted workspace. It also removes dead-PID agent-ops tmp entries and runs `clean-scratch` when that is installed. It previews unless `--apply` is given.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-13
- **Read when:** cleaning an offload host such as the laptop or server on its own, setting up `[host_clean]` in a host's `host.toml`, or asking why a peer's offload workspace stayed.
- **Search terms:** host-clean, host_clean, offload workspace cleanup, warm clone, warm_root, workspace_roots, peer cleanup, clean-scratch.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.host-clean-preview` | Preview what this host would remove, keep, prune, and close. | human, llm | cli |
| `feat.host-clean-apply` | Apply that pass with `--apply`, keeping dirty, unmerged, young, and busy trees. | human, llm | cli |

## How to get to it

On the host itself, run `agent-ops host-clean`. Settings live in the `[host_clean]` table of `${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml`:

```toml
[host_clean]
warm_root = "/home/user/Work"            # parent of the warm clones
workspace_roots = ["/mnt/data/offload"] # where dispatch-* workspaces live
workspace_retention_hours = 336         # default 336
```

`clean-scratch` reads its own `[fast_tmp]` and `[disk_scratch]` tables from the same file.

## Driving it

1. Run `agent-ops host-clean`. Expect a summary line, then one line per workspace removed or kept with its reason, each branch, each stale worktree record, each pane, each tmp path, and the `clean-scratch` preview.
2. Run `agent-ops host-clean --apply` to delete what the preview listed.
3. Pass `--json` for a machine-readable report, `--no-fetch` to skip `git fetch origin` in warm clones that hold dispatch work, `--no-scratch` to skip `clean-scratch`, or `--config PATH` to read another `host.toml`.

A workspace is removed only when all of these hold. It is a `dispatch-*` directory under a workspace root. It is a worktree of a clone under `warm_root`. `git status --porcelain` is empty. HEAD is the path-named `dispatch/<id>` branch. That branch is in the clone's `master`, `main`, `origin/master`, or `origin/main`. The directory mtime is at least `workspace_retention_hours` old. No process has its cwd in the tree. Removal runs `git worktree remove` without `--force`, then deletes the branch.

Host cleanup keeps active dispatch workspaces and their branches even after a merge. Leftover branch pruning covers `dispatch/*`; `run/*` branches stay in the regular cleanup workflow.

## Gotchas

A peer only knows about a merge once its `origin/master` or `origin/main` contains it. Main merges returned dispatch branches locally, so a peer keeps those workspaces as `unmerged` until main pushes its integration branch to `origin`. A host with no `[host_clean]` table skips workspaces, branches, and panes, and says so in a note. Tmp and `clean-scratch` still run. A fetch failure is a note, not an error. The pass then uses local refs. A pane is closed only when it is not focused, its agent status is empty, `unknown`, `exited`, or `stopped`, and its cwd lies in a workspace that is removable or already deleted. Panes with a running, idle, or done agent are left to `agent-ops clean` on main. A host without `/proc` keeps every workspace. `host-clean` is an orchestrator command, so a dispatched worker is refused. It installs no timer.

## Verification

- Temp-dir Git replays live in `plugin/tests/test_host_clean.py`.
- Main-driven peer cleanup is in [Offload dispatch](offload-dispatch.md). State, tmp, and local worktree cleanup on main is in [Deterministic cleanup](deterministic-cleanup.md).
