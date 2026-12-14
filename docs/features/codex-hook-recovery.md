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
2. If the open Codex process still reports changed plugin contents, finish its
   turn. Record session-local watches and their restart commands. For a Herdr pane,
   run `agent-ops codex-hook-incidents --resume-pane PANE` before exiting. Copy the
   printed command, which keeps the recorded launch flags, then exit and run it
   in the same pane. The helper refuses launches with options it cannot safely
   reuse, such as `--worktree`. For a manual resume, get the thread ID from
   `/status` and run `codex` with the original launch flags followed by
   `resume SESSION_ID` in the same project directory and account.
3. Check the resumed thread with a prompt and a Stop event. A fresh thread on the
   verified installation should also run both hooks. Inspect the managed launch
   result or decision brief if startup remains blocked.

## Gotchas

Opening `/hooks` leaves the running thread's hook state as it was. Project hook
declarations need their own review. Automatic approval covers source-verified
owner-local plugin hooks. Follow the displayed hook source when a blocker remains.
[Hook installation and managed launch reference](../../plugin/README.md#install)

## Verification

- The December 10 rollout used Codex CLI `0.175.0` with a loopback model and
  Agent Ops installed revision `574ba4c` on omarchy-main. The open thread had stale
  UserPromptSubmit and Stop hooks. Same-thread resume restored both, and a fresh
  session ran both.
  Shared knowledge record `agent-ops-live-rollout-574ba4c`.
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
