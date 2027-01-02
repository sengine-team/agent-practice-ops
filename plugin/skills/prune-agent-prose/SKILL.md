---
name: prune-agent-prose
description: Use when auditing AGENTS.md, skills, rules, or architecture markdown docs for context bloat, converting enforceable prose into lints, types, or tests, or running a blinded A/B/C ablation eval to prove which agent-facing text earns its context window. Do not use to mine runtime traces and cache telemetry for new guardrails (use garden-guardrails) or edit docs/features/** and .agents/skills/verify-app/SKILL.md (use maintain-verification-skill).
---

# Prune and empirically ablate agent-facing prose

Audit all unstructured agent-facing text in a repository, replace everything mechanically enforceable with Layer 1–3 checks (code, types, lints, tests), and prove empirically with a blinded ablation eval which remaining text actually earns its context window.

## 1. Inventory and classify every agent-facing file (and code comments)

List every `AGENTS.md`, `CLAUDE.md`, skill, rule, and architecture/spec Markdown file (`docs/architecture.md`, `docs/architecture/**`, `docs/specs/**`) with its byte size, and scan source files for comment bloat.

**Explicit exemptions:** Do **not** delete or ablate `docs/features/**` or `.agents/skills/verify-app/SKILL.md`. Feature docs describe external human- and LLM-driven contracts by design, and `verify-app` owns live Layer 3 driving; keep them maintained via `maintain-verification-skill` rather than prose pruning.

Classify each distinct claim or comment in the audited files into one of three buckets:

1. **Restates code, types, or git history** (including bloated `docs/architecture.md` / `docs/architecture/**` sections that narrate internal functions, step-by-step code paths, or dated test receipts, plus narrating comments, changelog comments, and commented-out code) → **delete** (rely on `investigate` for live code walkthroughs; if external operator behavior was mixed into `docs/architecture/`, migrate it to `docs/features/` via `migrate-features` if `agent-practice-builds` is installed, or note the missing provider and move it manually before deleting).
2. **Mechanically enforceable** (including comments stating an invariant, precondition, or ordering requirement) → **convert** into a linter rule (Ruff, Clippy, ESLint, basedpyright), an `agent-practice-sprawl` boundary/smell check (`narrating-comment`, `hedging-comment`, `changelog-comment`, `commented-out-code`), a typed API, an assertion, or a unit/smoke test, then **delete the prose/comment**.
3. **Irreducible judgment call or non-obvious *why*** (external constraint, subtle bug workaround, protocol quirk) → **candidate to keep**, only if concise (and for docs/skills, proven in step 3).

## 2. Prune and enforce before evaluating

Move all bucket-2 rules into `just check` / `just ci` first, delete bucket-1 and migrated bucket-2 prose, and shrink root instructions (`AGENTS.md`) to only what automated checks cannot catch. Verify `just ci` passes on the pruned baseline.

## 3. Run a blinded ablation eval on remaining prose

Before keeping any remaining instructions, docs, or skills, test whether they measurably improve outcomes:

1. **Tasks and rubric:** Pick 1–2 representative real tasks from the repo with an objective scoring rubric and automated stress/probe tests.
2. **Pre-register the prune rule** before running any replicate (for example: *drop the larger text set unless its median score beats the smaller set by at least 2 points*).
3. **Isolate 3 conditions** on clean git commits / worktrees that differ **only** in the agent-facing text under test, running **3 fresh isolated replicates per condition**:
   - **A:** Full current instructions and skills.
   - **B:** Domain-only instructions (no generic workflow prose).
   - **C:** Minimal root instructions only (0 skills or extra docs).
4. **Audit transcripts for leaks:** Inspect each replicate's transcript to verify which docs/skills were actually opened vs. merely sitting unused in the system prompt, and confirm no cross-condition contamination.
5. **Grade blinded artifacts only:** Strip branch names, commit SHAs, and agent notes from the resulting diffs and built artifacts. Grade with a separate judge model plus the automated probe tests.

## 4. Report scorecard and delete losers

Publish a concise scorecard covering:

- Per-condition median and spread across the 3 replicates.
- Which docs and skills were never opened.
- Concrete places where extra prose helped vs. hurt (over-engineering, wasted turns, wrong detours).

Delete every instruction, doc, or skill that fails the pre-registered prune rule. Convert any recurring failure modes exposed by the eval into Layer 1–3 tests or lints — never into new prose.
