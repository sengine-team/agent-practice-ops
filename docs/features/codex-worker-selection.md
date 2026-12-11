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
- **Search terms:** Codex model, worker-codex-until, quota, hook trust, model rotation.

## Sub-features

| ID | Operator action | Actors | Surfaces |
| --- | --- | --- | --- |
| `feat.rotate-worker-models` | Rotate ordinary Codex dispatches through a model list. | human, llm | cli |
| `feat.select-codex-until` | Select Codex until a timezone-aware cutoff. | human, llm | cli |
| `feat.hold-codex-worker` | Observe a launch held for quota or hook trust. | human, llm | cli |

## How to get to it

In the Agent Ops state directory, use the file `worker-codex-until`. The default directory is `~/.local/state/agent-ops/`. Use the verification fixture to exercise the rule.

## Driving it

1. Write a future ISO 8601 timestamp with an offset to the file. With quota available, a worker requested for another provider uses Codex. The default model is `gpt-6.2-sol`.
2. With `--kind codex` or no explicit provider, pass `--model gpt-6.2-astra` to dispatch to request that exact Codex model.
3. If quota is exhausted or unavailable, check the reported reason. If hook trust blocks startup, inspect the recorded hook error. The worker stays unstarted.
4. After expiry, the requested provider can run again. Remove the file to end the rule early.

Outside the cutoff, set `AGENT_OPS_CODEX_MODELS` to a comma-separated list and dispatch with `--kind codex`. Successive unpinned workers cycle through the list in order. An empty list lets Codex choose.

## Gotchas

Include the time zone. Standing leader rotation has its own provider policy.

## Verification

The cutoff and tick replays passed with fixture quota and hook responses. They checked the selected provider and model, expiry, and held launches.
