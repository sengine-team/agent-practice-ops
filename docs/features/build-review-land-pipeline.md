---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-27
actors: [human, llm]
surfaces: [cli]
---

# Drive deterministic build, review, and fast-forward landing

Automate the build -> verify clean commit -> review -> fast-forward merge workflow in one deterministic CLI command.
Eligible integration branches publish automatically to `origin`.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-27
- **Read when:** running `agent-ops pipeline` to chain a build worker, reviewer, and fast-forward landing without
  manual polling.
- **Search terms:** agent-ops pipeline, build review land, fast-forward merge, --push, --review-kind, --review-model,
  --strength, --effort, --dispatch.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.pipeline-build-review-land` | Dispatch or attach to a build worker, verify a clean commit, dispatch a reviewer on that commit, wait for a clean review brief, and fast-forward merge into the target integration branch. | human, llm | cli |
| `feat.pipeline-explicit-push` | Use `--push` to request publication explicitly and `--remote` to choose the destination. | human, llm | cli |

## How to get to it

To start a new build and drive all stages, run `agent-ops pipeline <repo> "<task>" --design <repo-relative.md>`. Use
`--scope existing-module-fix` or `--scope docs-only` in place of `--design` for routine work. To attach to an active
build, run `agent-ops pipeline --dispatch <dispatch_id>`.

## Driving it

1. The build stage defaults to the configured host and `agent-practice-quota-select` task routing (`build`). Pass
   `--kind`/`--model` to override that routing. When `--kind` is omitted, `--strength` (`fast`, `balanced`, `max`, or
   `frontier`) and `--effort` (`low`, `medium`, `high`, or `xhigh`) go to the build pick. An explicit model flag
   replaces the picked model and keeps the pick's effort flag. If the installed quota-select rejects those flags, the
   pick runs again without them. When `--review-kind` and `--review-model` are both omitted, the reviewer host is a
   different model family from the builder (`claude` → `codex`, `codex` → `grok`, `grok` or `agy` → `claude`; unknown
   builder → `claude`). `--review-effort` still goes to that host. `--review-strength` is a quota-select hint and
   does not apply once that family, or an explicit `--review-kind`, is set. An explicit `--review-kind` or
   `--review-model` is kept.
2. The pipeline polls for a manual `info` completion brief for the build dispatch (ignoring auto-stop notices and
   `decision` briefs) and stops cleanly if the build files a `blocker` brief or times out.
3. Before dispatching the reviewer, the pipeline verifies the build worktree is clean, matches
   `refs/heads/dispatch/<id>`, and has commits ahead of its base commit.
4. The pipeline dispatches a read-only `review` worker. The prompt carries the original task and the acceptance
   contract, then the commit SHA and diff range. It tells the reviewer to derive behavior from the diff and the
   surrounding code before reading the build brief. The pipeline then waits for a clean manual `info` review brief
   (stopping on `blocker` briefs or non-clean verdicts such as `Changes requested` or `FAIL`).
5. Before landing, the pipeline re-verifies that the worktree is clean, the branch still points to the reviewed
   commit, the primary checkout is clean on the integration branch, and the target branch can fast-forward (`git
   merge --ff-only`). On success it removes the build worktree, deletes the dispatch branch, and marks the dispatch
   `merged`.
6. After a fast-forward advances the target, the pipeline pushes to a configured `origin` for `master`, `main`, the
   default branch on `origin`, or any branch with a matching remote-tracking ref. It skips automatic pushes for
   `run/` and `dispatch/` branches. Use `--push` to request a push explicitly or `--push --remote <name>` to choose
   another remote. Pass `--json` for structured output.

`--local-only` lands one run without pushing anything, including a retry of an earlier failed push, and cannot be
combined with `--push`. The output says `(not pushed: local-only)` and `--json` reports `local_only: true`. It does
not persist: a later managed push of the target includes the commit. Use the setting below to prevent that.

To keep a repository's landings local, run `git config agent-ops.localOnly true` in it. The pipeline, automatic
dispatch merges and verification batches then skip publication, and `pipeline --push` refuses before merging. The
setting lives in the local Git config, so it persists and is never committed. A value that is not a boolean also
counts as true. If Git cannot read the setting, Agent Ops neither pushes nor skips the push: the merge or batch
waits with an error naming the setting. A plain `git push` outside Agent Ops is not blocked.

## Gotchas

- A failed push can block the next landing. The pipeline retries only a recorded failure for the same repository,
  remote, branch and unchanged local tip after other landing holds clear. A successful mirror push cannot clear an
  `origin` hold.
- If the integration branch diverged or the build branch gained an unreviewed commit after review started, the
  pipeline refuses to merge and leaves the worktree intact.
- Workers cannot invoke `agent-ops pipeline`; the orchestrator guard restricts it to operator and standing leader
  shells.
- Use `agent-ops verify-batch clear [--repo PATH]` from a clean checkout to clear an orphaned
  or superseded pending batch on `master`. If any pending member is in the current tip's
  history, the tip must have a recorded passing full check and be newer than that member.
  The command refuses to clear a batch that contains the current tip.
- If every pending member is strictly behind `master`, check out the current tip in a
  clean worktree and run `agent-ops verify --full` to record a fresh full check before
  clearing the batch.
- Clearing archives active events under the batch folder's `archive/` directory, appends
  a terminal `stale-cleared` marker, and resolves the batch blockers. It clears associated
  push holds when their commits have left the tip's history or are verified on the recorded
  remote. Repeated
  held-batch blockers for the same tip reuse an open brief and enforce a 30-minute cooldown.

## Verification

- Real-Git integration and CLI replays (covering default config/quota routing, explicit review overrides, explicit
  push requests, build blockers, dirty worktrees, unclean reviews, non-fast-forward divergence, and unreviewed branch
  moves) passed in `plugin/tests/test_pipeline.py`.
