---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli]
---

# Drive deterministic build, review, and fast-forward landing

Automate the build -> verify clean commit -> review -> fast-forward merge workflow in one deterministic CLI command, pushing only when `--push` is explicitly requested.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Read when:** running `agent-ops pipeline` to chain a build worker, reviewer, and fast-forward landing without manual polling.
- **Search terms:** agent-ops pipeline, build review land, fast-forward merge, --push, --review-kind, --review-model, --strength, --effort, --dispatch.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.pipeline-build-review-land` | Dispatch or attach to a build worker, verify a clean commit, dispatch a reviewer on that commit, wait for a clean review brief, and fast-forward merge into the target integration branch. | human, llm | cli |
| `feat.pipeline-explicit-push` | Push the merged integration branch to the remote only when `--push` is explicitly passed. | human, llm | cli |

## How to get to it

Run `agent-ops pipeline <repo> "<task>"` to start a new build worker and drive all stages, or `agent-ops pipeline --dispatch <dispatch_id>` to attach to an active build dispatch.

## Driving it

1. Both build and review stages default to the configured host and `agent-practice-quota-select` task routing (`build` and `review` tasks). Pass `--kind`/`--model` or `--review-kind`/`--review-model` when overriding that routing. When a stage's kind flag is omitted, `--strength` (`fast`, `balanced`, `max`, or `frontier`) and `--effort` (`low`, `medium`, `high`, or `xhigh`) go to the build pick, and `--review-strength` / `--review-effort` go to the reviewer. An explicit model flag replaces the picked model and keeps the pick's effort flag. If the installed quota-select rejects those flags, the pick runs again without them.
2. The pipeline polls for a manual `info` completion brief for the build dispatch (ignoring auto-stop notices and `decision` briefs) and stops cleanly if the build files a `blocker` brief or times out.
3. Before dispatching the reviewer, the pipeline verifies the build worktree is clean, matches `refs/heads/dispatch/<id>`, and has commits ahead of its base commit.
4. The pipeline dispatches a read-only `review` worker referencing the exact commit SHA and diff range, then waits for a clean manual `info` review brief (stopping on `blocker` briefs or non-clean verdicts such as `Changes requested` or `FAIL`).
5. Before landing, the pipeline re-verifies that the worktree is clean, the branch still points to the reviewed commit, the primary checkout is clean on the integration branch, and the target branch can fast-forward (`git merge --ff-only`). On success it removes the build worktree, deletes the dispatch branch, and marks the dispatch `merged`.
6. Pass `--push` (and optional `--remote`, default `origin`) to push the target branch after a clean fast-forward merge. Pass `--json` for structured output.

## Gotchas

- If the integration branch diverged or the build branch gained an unreviewed commit after review started, the pipeline refuses to merge and leaves the worktree intact.
- Workers cannot invoke `agent-ops pipeline`; the orchestrator guard restricts it to operator and standing leader shells.

## Verification

- Real-Git integration and CLI replays (covering default config/quota routing, explicit review overrides, `--push` gating, build blockers, dirty worktrees, unclean reviews, non-fast-forward divergence, and unreviewed branch moves) passed in `plugin/tests/test_pipeline.py`.
