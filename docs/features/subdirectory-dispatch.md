---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli]
---

# Dispatch from a repository subdirectory

Give a build to the division responsible for a registered subdirectory. The worker receives a worktree of the containing repository.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Search terms:** registered subdirectory, dispatch scope, build worktree, investigation.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.dispatch-directory-build` | Route a build to the subdirectory’s division. | human, llm | cli |
| `feat.dispatch-directory-investigation` | Inspect the same directory in place. | human, llm | cli |

## How to get to it

From the dispatching desk, pass the registered directory as the first argument to `agent-ops dispatch`.

## Driving it

1. Run `agent-ops dispatch "$scope" "Update docs/civ-globe/index.md" --mode build --scope docs-only` for a division registered at `$scope`.
2. Look for the worker in that division’s `<short>:ao` workspace. Its working directory is the root of a fresh Git worktree. The worker sees committed files there.
3. For a read-only task, use `--mode investigate`. The worker starts in the registered directory and leaves the worktree count unchanged.

## Gotchas

Write build paths relative to the repository root. Uncommitted changes in the primary checkout stay there. A remote `--machine` launch uses that host's `repo_root`, or `workspace_root/dispatch-<id>` when `workspace_root` is set, and does not create a local worktree. See [Offload dispatch](offload-dispatch.md).

## Verification

The disposable Git replay passed. It checked the division, workspace label, working directory and original uncommitted edit for the build. It then checked the directory and worktree count for the investigation.
