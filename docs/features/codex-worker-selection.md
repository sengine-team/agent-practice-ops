---
kind: feature
status: active
date: 2026-12-11
last_verified: 2026-12-11
actors: [human, llm]
surfaces: [cli]
---

# Select Codex for workers until a cutoff

Set a deadline for worker dispatch, spawn and tick to use Codex. The rule applies to workers across runs.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-11
- **Search terms:** Codex model, worker-codex-until, quota, hook trust, model rotation, --strength, --effort.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.rotate-worker-models` | Rotate ordinary Codex dispatches through a model list. | human, llm | cli |
| `feat.select-codex-until` | Select Codex until a timezone-aware cutoff. | human, llm | cli |
| `feat.hold-codex-worker` | Observe a launch held for quota or hook trust. | human, llm | cli |

## How to get to it

In the Agent Ops state directory, use the file `worker-codex-until`. The default directory is `~/.local/state/agent-ops/`. Use the verification fixture to exercise the rule.

## Driving it

1. Write a future ISO 8601 timestamp with an offset to the file. With quota available, unpinned worker launches (`--kind` omitted) use Codex. The default model is `gpt-6.2-sol`.
2. Pass an explicit non-Codex `--kind` (such as `--kind grok` or `--kind claude`) to override the temporary cutoff for that dispatch; Agent Ops prints an override note and launches the requested host.
3. With `--kind codex` or no explicit provider, pass `--model gpt-6.2-astra` to dispatch to request that exact Codex model.
4. If quota is exhausted or unavailable for a pinned Codex launch, check the reported reason. If hook trust blocks startup, inspect the recorded hook error. The worker stays unstarted.
5. After expiry, unpinned workers return to normal quota selection. Remove the file to end the rule early.

Outside the cutoff, set `AGENT_OPS_CODEX_MODELS` to a comma-separated list and dispatch with `--kind codex`. Successive unpinned workers cycle through the list in order. An empty list lets Codex choose.

## Gotchas

Include the time zone. Standing leader rotation has its own provider policy.

While `worker-codex-until` is in the future, unpinned workers still launch Codex. `--effort` can set their effort. Outside the cutoff, `agent-ops dispatch` and `agent-ops pipeline` forward `--strength` and `--effort` to quota-select when you omit `--kind`. If quota-select rejects the flags, Agent Ops retries the pick and applies the requested tier and effort locally. Use `--model` to choose an exact model and `--effort` to override its default.

Sol, Neon, and Opus workers default to low effort. Sonnet, Terra, and Hydrogen workers default to medium. Grok workers default to `grok-4.7[fast=false,context=500k]` with medium effort. Antigravity worker units also default to Neon Low in research, consult, and plan modes. An active quota override supplies its own model and effort.

Use `--strength frontier` to prefer Astra when Codex has eligible quota. For complex UX work that needs Fable, pass `--kind claude --strength frontier`.

## Verification

- Commit `1b583f7` updated `worker-codex-until` so explicit non-Codex `--kind` choices supersede the temporary worker pin while unpinned workers still use Codex.
- The cutoff, rotation, and tick replays passed in `plugin/tests/test_dispatch_worker.py` and `plugin/tests/test_dispatch.py` with fixture quota and hook responses.
- Hint forwarding, the retry when an older quota-select rejects `--strength` or `--effort`, and explicit kind and model pins are covered in `plugin/tests/test_prompts.py`, `plugin/tests/test_oversee.py`, and `plugin/tests/test_pipeline.py`.
