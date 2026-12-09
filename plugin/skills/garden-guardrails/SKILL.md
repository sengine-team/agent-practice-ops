---
name: garden-guardrails
description: Use after a run, during a weekly review, or when agents keep making the same mistake. Reads run traces, stalls, and review findings and turns recurring failures into Layer 1-3 deterministic guardrails instead of longer prose.
---

# Garden guardrails from real traces

Turn recurring agent mistakes into deterministic checks so the ship gets stricter and faster over time without bloating `AGENTS.md`.

## 1. Collect recent traces

Inspect the real failure evidence before proposing any change:

- **Run event log:** `agent-runs events --since 7d` (or `~/.local/state/agent-runs/events.jsonl`) for `would-pause`, `pause`, `hook-error`, `config-error`, and `mode-bound` anomalies.
- **Per-repo ad-hoc shell log (`PreToolUse`):** `~/.local/state/agent-runs/adhoc/<repo>-<hash>.jsonl`, passively recorded on every `PreToolUse` shell call (`http-call`, `remote-op`, `repo-script`, `inline-script`, `service-op`) without spawning extra agents. Run `agent-runs garden --since 6h --repos <repo>` (or `1h`/`12h`/`24h`) to cluster recurring ad-hoc commands and blocked permission prompts.
- **Per-run ledgers:** `ledger.jsonl` in recent runs for `stall`, `block`, `collision`, and `consult` rejections.
- **Review & nightly reports:** recent `local-code-review` findings and `~/.local/state/knowledge-review/nightly/` verdicts (`CHECK` or `REVERT`).

## 2. Cluster recurring failure modes

Group incidents by root cause (not by symptom). Ignore one-off flukes; focus on any pattern that happened 2+ times or caused a silent regression.

## 3. Fix at the lowest deterministic layer

For each recurring failure mode, choose the **lowest** layer that can catch it automatically:

1. **Layer 1 — Architecture & APIs:** Make the illegal state unrepresentable (typed wrappers, narrower module boundary, shared helper, or wrap recurring ad-hoc `curl`/`ssh`/`rsync` commands into a deterministic CLI or `just` recipe).
2. **Layer 2 — Static analysis & tests:** Add a Ruff/Clippy/ESLint/basedpyright rule, an `agent-practice-sprawl` smell or boundary check, a regression test, or a mutation-tested invariant.
3. **Layer 3 — Runtime verification:** Add a `just smoke` check, `install-smoke` case, or `gui-sandbox` test that exercises the real artifact.
4. **Layer 4 — Prose (last resort):** Update a skill or propose a rule via `knowledge-remember propose` only when no deterministic check can express the invariant.

## 4. Report and apply cleanly

Present a short table (`Failure pattern | Count | Recommended layer | Concrete change`) and ask before editing repositories outside the current task scope. Never add a new prose rule if a Layer 1–3 check is feasible. To proactively audit and empirically ablate existing `AGENTS.md`, skills, and docs, use `prune-agent-prose`.
