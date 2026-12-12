---
kind: feature
status: active
date: 2026-12-12
last_verified: 2026-12-12
actors: [human, llm]
surfaces: [cli]
---

# Pre-approve Claude and Codex workspace folder trust

Write Claude and Codex workspace trust for the launch directory before the worker starts, so a new pane does not stop on the folder-trust dialog.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-12
- **Read when:** dispatching a Claude or Codex worker, or diagnosing a pane that still waits on folder trust.
- **Search terms:** folder trust, hasTrustDialogAccepted, trust_level, Claude, Codex, dispatch pre-approval.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.preapprove-claude-folder-trust` | Mark the resolved launch path trusted in the Claude config before start. | llm | cli |
| `feat.preapprove-codex-folder-trust` | Mark the resolved launch path trusted in the Codex config before start. | llm | cli |

## How to get to it

Dispatch a worker with `agent-ops dispatch REPO "TASK" --kind claude` or `--kind codex`. Quota-select may also pick those hosts when `--kind` is omitted. The write happens in the dispatch path before verified startup.

## Driving it

1. Dispatch a Claude or Codex worker into a directory that is not yet trusted.
2. Confirm the host config now trusts the resolved launch path: Claude `hasTrustDialogAccepted` is true, or Codex `trust_level` is `"trusted"`.
3. Repeat the same launch. The second write is a no-op when the path is already trusted.
4. If the pane still shows a trust dialog, inspect the visible screen. Hook review, login, and other non-trust prompts stay for the owner.

## Gotchas

Grok and Antigravity still use visible-screen trust confirmation. A missing host config is created when its parent directory is writable. An unreadable or invalid config is skipped. The write follows `CLAUDE_CONFIG_DIR` and `CODEX_HOME` when those variables are set.

## Verification

- The 2026-12-12 dispatch change, commit `186f431`, added Claude and Codex folder-trust pre-approval.
- Isolated config and dispatch replays live in `plugin/tests/test_folder_trust.py`. Live host launches are Unrun (external side-effect).
