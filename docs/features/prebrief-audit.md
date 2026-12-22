---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-19
actors: [human, llm]
surfaces: [cli, hook]
---

# Check the worktree before a completion brief

Run `agent-ops check-worker` before filing a completion brief. It reports Sprawl failures, test-audit findings, and a merge conflict against the integration branch as a pass or a fail.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-19
- **Read when:** filing a completion brief, or deciding whether Stop should block that brief.
- **Search terms:** pre-brief audit, check-worker, completion brief, test audit, Sprawl, merge conflict.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.run-check-worker` | Run the audit from the command line and save a Sprawl receipt. | human, llm | cli |
| `feat.stop-prebrief-gate` | Block Stop before the automatic completion brief when the opted-in audit fails. | llm | hook |

## How to get to it

From the worktree, run `agent-ops check-worker`. Add `--root` to audit another checkout. Add `--json` for the structured report. Stop runs the same audit only after you opt in.

## Driving it

1. `agent-ops check-worker` exits 0 when the audit passes, 1 when it fails, and 2 when `--root` is not a directory.
2. When `agent-practice-sprawl.toml` is present, the audit runs `agent-practice-sprawl check --no-update --format json --root` on that worktree. A missing `agent-practice-sprawl` command fails. No toml file skips Sprawl.
3. Test-audit looks in the worktree’s `scripts/` directory first. If the Git common directory is named `.git`, it also looks in the sibling `agent-practice-builds/scripts/` directory as a fallback. In each location it prefers `audit_tests.py` and accepts `test_audit.py`. The builds auditor receives changed test paths and Rust modules with inline test attributes. The legacy script receives all changed files. An empty input or a missing script skips test-audit.
4. Changed files start from the first verified ref among `origin/HEAD`, `master`, and `main`. The three-dot diff keeps added, copied, modified, and renamed paths that are still files. A failed three-dot diff fails the audit. Unstaged and staged diffs use the same filter. Untracked files are the non-ignored ones. A failed worktree listing fails the audit as `prebrief` / `git`.
5. The audit runs `git merge-tree` of `HEAD` against the integration branch. It prefers local `agent-ops.integrationBranch`, then local `master`, then local `main`. Conflicted paths fail the audit as `prebrief` / `merge`. A missing integration branch, a merge-tree that Git cannot finish, or a conflict status with no paths also fails. A clean merge adds no finding.
6. Sprawl rows with severity `fail` fail the audit. Warnings do not. Invalid JSON, or a report with no findings array, fails Sprawl and test-audit. A nonzero exit with no fail rows fails both. Every test-audit row fails the audit.
7. Only `agent-ops check-worker` writes a receipt, and only when Sprawl is `pass`, it did not time out, and the fingerprint was computed. The file is `<state-dir>/prebrief/<first 16 hex of the SHA-256 of the resolved worktree path>.json`. The state dir is `$AGENT_OPS_STATE_DIR`, else `$XDG_STATE_HOME/agent-ops`, else `~/.local/state/agent-ops`. The fingerprint includes the Sprawl executable path, contents and reported version, HEAD, `git diff HEAD`, with full binary changes, and the path and SHA-256 of each untracked file. Untracked symlinks and special files disable receipt reuse. A receipt is saved only when that fingerprint is the same before and after the checks.
8. Set `AGENT_OPS_PREBRIEF_AUDIT` to `1`, `true`, or `yes`, or leave an untracked `.claude/agent-ops-prebrief-audit.local` marker, and Stop runs the audit before the automatic completion brief. A tracked marker does not opt in.
9. Stop allows Sprawl 4 seconds and test-audit 2 seconds, and it stops starting commands 8 seconds after the hook call starts. The command line allows 120 seconds for each. A timeout fails. If the opted-in worktree cannot be resolved, Stop blocks. A receipt for the same fingerprint lets Stop skip Sprawl and still run test-audit. Stop does not hash the tree unless it is deciding whether a saved receipt still applies.
10. A failing Stop audit returns the host block reply and does not file the automatic brief.

## Gotchas

The command line always runs the audit. Stop runs it only after the environment opt-in or the untracked marker. A Sprawl timeout on Stop means run `agent-ops check-worker` so the full check can record a receipt.

## Verification

- `plugin/tests/test_prebrief_audit.py` covers a Sprawl fail, a warning-only pass, a missing Sprawl command, test-audit findings, the sibling builds script, Stop opt-in, the receipt skip, `check-worker --json`, a `agent-practice-sprawl.toml` merge conflict against `master`, a clean merge onto `master`, and the Stop block before the automatic brief.
- `plugin/tests/test_dispatch_worktree.py::test_sprawl_toml_merge_conflict_after_protected_hold_release` covers the same conflict at dispatch integration after the lead releases the protected-config hold.
