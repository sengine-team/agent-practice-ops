---
kind: feature
status: active
date: 2026-12-10
last_verified: 2026-12-14
---

# Codex hook recovery

After a verified Agent Ops rollout, resume a Codex thread if its open process still
reports that the plugin's hooks need approval.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-14
- **Read when:** Codex reports hook review after an Agent Ops update.
- **Search terms:** verified rollout, hook approval, Codex resume, managed launch.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.verify-codex-hook-source` | Check and approve hooks from a verified local plugin. | human, llm | cli |
| `feat.resume-codex-thread` | Resume an affected thread after a verified reinstall. | human, llm | cli, tui, hook |
| `feat.check-managed-codex-start` | Inspect a managed launch and its hook blocker. | human, llm | cli, tui |

## How to get to it

Use the [Codex installation steps](../../README.md#install-for-one-host) for a
verified rollout. Use `agent-ops trust-codex-hooks --dry-run` to inspect the shipped
Agent Ops hooks. A managed launch also checks hook trust before it starts Codex.

## Driving it

1. Verify the rollout revision and the persisted hook approvals. The installer
   checks the installed plugin against its source and confirms that recorded trust
   matches the same content.
2. Bring each affected session to a clean checkpoint. Finish its turn and settle
   any draft, queued input or background work before exiting. Record session-local
   watches and their restart commands. Run `agent-ops codex-hook-incidents --resume-pane PANE`
   to check the resting pane and print the resume command. The helper refuses
   unsupported options such as `--worktree` and requires the original explicit
   model, reasoning effort and `--no-daemon`. For a manual resume, get the thread
   UUID from `/status` and use the same checks. Defer if you cannot verify those
   settings and the original approved flags.
3. Exit Codex gracefully and verify the old process has stopped so the thread has
   only one writer. Keep the old pane and tab. For every restart, open a fresh
   shell in a new pane in its own new tab in the same Herdr workspace, even when
   the old pane appears to have current IDs. Run the printed command under the
   original account. A manual resume uses the same project directory and original
   flags followed by `resume SESSION_ID`. Let Herdr set the new shell's identity.
4. Record the new PID, pane and tab, original thread UUID and installed hook trust
   for each affected session. From the resumed Codex tool shell, compare
   `HERDR_PANE_ID` and `HERDR_WORKSPACE_ID` with live Herdr and check that
   `collie walky who` marks the new address `(you)`. Verify a fresh
   UserPromptSubmit and Stop from the resumed session. A fresh thread on the
   verified installation should also run both hooks. If a check is blocked, record
   the exact deferred blocker and keep that session's verification pending. Keep
   the rollout open while any affected session lacks a verified result or a
   recorded blocker. Inspect the managed launch result or decision brief if
   startup remains blocked.

## Gotchas

Opening `/hooks` leaves the running thread's hook state as it was. Project hook
declarations need their own review. Automatic approval covers source-verified
owner-local plugin hooks. Follow the displayed hook source when a blocker remains.
[Hook installation and managed launch reference](../../plugin/README.md#install)

## Verification

- The December 10 rollout used Codex CLI `0.175.0` with a loopback model and
  Agent Ops installed revision `574ba4c`. The open thread had stale
  UserPromptSubmit and Stop hooks. Same-thread resume restored both, and a fresh
  session ran both.
- Agent Ops checkout `a4b6b89` passed the managed-launch and source-check cases in
  `plugin/tests/test_codex_local_plugins.py` and `plugin/tests/test_codex_fallback.py`.
- With Codex `0.175.0` and Herdr `0.9.5-local.workspace-10.1`, the isolated
  `just smoke-codex-rollout 5001373 fdc4600` run passed. The two stale hook errors
  produced one incident brief. The resumed thread kept its transcript and queued
  message, and both resumed and fresh threads ran both hooks.
- The same runner reproduced both stale errors for `5d62632` to `574ba4c` but
  stopped before resume when it found zero incident briefs.
- On December 14, the checkout printed the resume command with the recorded flags
  for a resting Herdr pane whose composer had no dividers. The replay in
  `plugin/tests/test_codex_hook_incidents.py` covers a draft, active work and an
  unrecognized footer.
