---
kind: feature
status: active
date: 2026-12-13
last_verified: 2026-12-13
actors: [human, llm]
surfaces: [cli, hook]
---

# Use Ops with the rest of the Agent Practice suite

Launch workers through Herdr, quota-select, and folder-trust pre-approval, then leave Builds, Sprawl, Docs, and suite-doctor in charge of their own checks.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-13
- **Read when:** dispatching a worker, reading a garden digest, or checking whether Ops or a sibling tool owns a failed gate.
- **Search terms:** suite integration, Herdr, quota-select, folder trust, wait-for-cpu, Sprawl, Docs, suite-doctor.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.dispatch-suite-routing` | Dispatch with quota-select strength and effort, or pin `--kind` and `--model`. | human, llm | cli |
| `feat.garden-suite-checks` | Read Sprawl and Docs findings from `agent-ops garden`. | human, llm | cli |

## How to get to it

Run `agent-ops dispatch` from a leader desk. Run `agent-ops garden` for the suite checks Ops itself performs. Run `suite-doctor.sh` from the Agent Practice Suite checkout for host-registry health.

## Driving it

1. Dispatch without `--kind`. While `worker-codex-until` is still in the future, an unpinned worker stays on Codex, `--strength` and `--effort` are not forwarded, and Codex hook-review fallback is off. After that pin expires, Ops forwards `--strength` and `--effort` to quota-select when those flags are set, and an `agent-quota` override wins before quota-select and turns hook-review fallback off. After the pin expires, if `--model` is omitted and no override won, a Codex session that would stop at hook review starts the next scored non-Codex host, or Claude if quota-select returns none.
2. Confirm the tab and pane labels match the workspace: `<workspace label>` for a sole or primary tab (such as `books:ovr` or a new `books:ao`) and `<workspace label>-<suffix>` for additional tabs (such as `books:ao-workshop-epubcheck` or `books:ovr-int-<slug>`). Run `agent-ops relabel` to preview renames on existing tabs without changing anything, or `agent-ops relabel --apply` (also run by `agent-ops oversee --focus` and `agent-ops layout`) to rename them in place.
3. For a Claude or Codex worker, confirm folder trust was written before startup. See [folder-trust pre-approval](folder-trust-preapproval.md).
4. Before heavy `just ci`, run `wait-for-cpu` when parallel builds may be active and the command is on `PATH`. Builds PreToolUse may also deny a raw suite command and point at `just test` or `just ci`.
5. Run `agent-ops garden`. Expect Sprawl fail counts and failed Docs checks in the digest when those configs exist.
6. Run `./suite-doctor.sh --host auto` from Agent Practice Suite to check installed host plugins, staged hashes, and symlinks.

## Gotchas

Ops does not run suite-doctor. A passing Ops hook is not a passing `just ci`. Garden reports Sprawl and Docs failures. It does not repair them.

## Verification

- Quota hint forwarding is covered in `plugin/tests/test_prompts.py`, `plugin/tests/test_oversee.py`, and `plugin/tests/test_pipeline.py`.
- Folder-trust pre-approval is covered in `plugin/tests/test_folder_trust.py`.
- The architecture note [Suite integration](../architecture/suite-integration.md) records the sibling-tool boundaries.
