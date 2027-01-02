---
name: garden-guardrails
description: Use after a run, during a weekly review, or when agents repeat mistakes or burn uncached tokens to analyze usage, events, and ad-hoc traces and turn recurring failures into Layer 1-3 deterministic guardrails. Do not use to audit and ablate existing AGENTS.md or skill prose with blinded evals (use prune-agent-prose) or triage overnight service outages (use triage-alerts).
---

# Garden guardrails from real traces

Turn recurring agent mistakes and cache-efficiency leaks into deterministic checks so the ship gets stricter and faster over time without bloating `AGENTS.md`.

## 1. Collect recent traces and cache telemetry

Inspect the real failure and token-efficiency evidence before proposing any change:

- **Token & cache-efficiency telemetry:** run `agent-ops usage --since 24h` (or `7d`, `--division`, `--repo`, `--run`, `--host`, `--model`, `--json --turns`) and `agent-ops garden --since 24h --json`. Inspect `uncached_input`, `cache_read`, `cache_write`, `output`, `reasoning`, `total_input`, `cache_hit_rate`, and flagged low-cache-hit outliers (default `<60%` on `2+`-turn sessions; configurable via `[garden] cache_hit_threshold`, `AGENT_OPS_CACHE_HIT_THRESHOLD`, or `--min-cache-hit-rate`).
- **Run event log:** `agent-ops events --since 7d` (or `~/.local/state/agent-ops/events.jsonl`) for `would-pause`, `pause`, `hook-error`, `config-error`, `mode-bound`, and `token-usage` completion events.
- **Per-repo ad-hoc shell log (`PreToolUse`):** `~/.local/state/agent-ops/adhoc/<repo>-<hash>.jsonl`, passively recorded on every `PreToolUse` shell call (`http-call`, `remote-op`, `repo-script`, `inline-script`, `service-op`) without spawning extra agents. Run `agent-ops garden --since 6h --repos <repo>` (or `1h`/`12h`/`24h`) to cluster recurring ad-hoc commands and blocked permission prompts.
- **Per-run ledgers:** `ledger.jsonl` in recent runs for `stall`, `block`, `collision`, and `consult` rejections.
- **Review & nightly reports:** recent `local-code-review` findings and `~/.local/state/knowledge-review/nightly/` verdicts (`CHECK` or `REVERT`).

Garden routes unread notices for a former standalone repo inbox to its uniquely configured division. It also routes unread `agent:` and `dispatch:` inbox findings for closed local workers to the division recorded on their dispatch. The closed-worker check needs a valid Herdr pane list and an unambiguous dispatch record.

Garden sends one normal-priority escalation handoff for a given set of finding keys and dispositions. A new digest timestamp alone leaves the receipt unchanged.

Use [repository maintenance](../../../docs/features/repository-maintenance.md) for GitHub issues, upstream changes, lockfile findings, and CI on a repository branch.

## 2. Cluster recurring failure modes and cache-efficiency outliers

Group incidents by root cause (not by symptom). Ignore one-off flukes and single-turn cold starts; focus on any pattern that happened 2+ times, caused a silent regression, or triggered a multi-turn low-cache-hit outlier.

For every flagged cache-efficiency outlier, inspect per-turn progression (`agent-ops usage --transcript <path> --json --turns`) and classify which root cause drove the low `cache_hit_rate`:

- **Cache-busting dynamic prefixes:** changing timestamps, random IDs, volatile git/status snapshots, or reordered tool/skill lists injected near the start of the system prompt or bootstrap message invalidate the cached prefix on every turn (`cache_read` resets to near zero mid-session while `uncached_input` or `cache_write` spikes).
- **Premature pane restarts:** closing, rotating, or re-spawning worker or leader panes after only a few turns discards a warm prefix cache and pays cold-start input/cache-write cost repeatedly across dispatches.
- **Uncached prompt bloat:** inlining large logs, full source files, or repetitive prose blocks into each turn inflates `uncached_input` and `cache_write` without improving hit rate.

## 3. Fix at the lowest deterministic layer

For each recurring failure mode or cache-efficiency regression, choose the **lowest** layer that can catch or prevent it automatically:

1. **Layer 1 — Architecture & APIs:** Make the illegal or cache-busting state unrepresentable. Keep system/bootstrap prefixes byte-stable and move volatile state (timestamps, dynamic status, task deltas) to the tail or file-backed pointers; reuse warm panes and tune rotation/idle grace thresholds instead of restarting panes prematurely; pass compact summaries or file paths instead of inlining large blobs; wrap recurring ad-hoc `curl`/`ssh`/`rsync` commands into a deterministic CLI or `just` recipe.
2. **Layer 2 — Static analysis & tests:** Add a Ruff/Clippy/ESLint/basedpyright rule, an `agent-practice-sprawl` smell or boundary check, a prompt-prefix stability test, a cache-hit-rate regression test on recorded transcripts, or a mutation-tested invariant.
3. **Layer 3 — Runtime verification:** Add a `just smoke` check, `install-smoke` case, `agent-ops usage --min-cache-hit-rate` threshold gate, or `gui-sandbox` test that exercises the real artifact.
4. **Layer 4 — Prose (last resort):** Update a skill or propose a rule via `knowledge-remember propose` only when no deterministic check can express the invariant.

## 4. Report and apply cleanly

Present a short table (`Failure or cache pattern | Count / Hit rate | Recommended layer | Concrete change`) and ask before editing repositories outside the current task scope. Never add a new prose rule if a Layer 1–3 check is feasible. To proactively audit and empirically ablate existing `AGENTS.md`, skills, and docs, use `prune-agent-prose`.
