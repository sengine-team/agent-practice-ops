---
name: maintain-verification-skill
description: Use when running periodic upkeep on a repository's .agents/skills/verify-app/SKILL.md and docs/features/ map to keep human- and LLM-driven verification accurate without masking product regressions.
---

# Maintain a project verification skill and feature map

Keep `.agents/skills/verify-app/SKILL.md` and `docs/features/**` accurate as a repository evolves. Standing division leaders (`ovr:<short>`) or repo maintainers run this loop periodically (for example during weekly gardening or when `agent-practice-docs check` flags stale feature docs).

## 1. Hard write boundary (never mask regressions)

- You may edit **only** `.agents/skills/verify-app/SKILL.md` (plus its helper scripts) and `docs/features/**`.
- **Never** edit product source code, production configs, or weaken assertions to make a failing check pass.
- **Intentional-change proof rule:** You may update `docs/features/<slug>.md` to match changed behavior (`changed`) **only** when you cite a specific commit SHA or approved plan/spec that explicitly intended the change. Without that proof, any mismatch between live behavior and the feature doc is **`blocked`** (possible product regression).

## 2. Select only changed or stale features

1. Read `.agents/skills/verify-app/SKILL.md` and its **Feature-to-Source Map**, plus `docs/features/README.md`.
2. For each active `docs/features/<slug>.md`, check whether any mapped source path changed since its `last_verified` date (`git log --since <last_verified> -- <paths>`), or whether `agent-practice-docs check` flagged it stale.
3. Inspect only the changed or stale features in read-only mode (for bounded batches across multiple changed features, inspect them in parallel without unbounded fan-out). Check both **human-driven** and **LLM-driven** surfaces.

## 3. Run one live drive pass

1. Execute **Doctor** and **Launch** from `.agents/skills/verify-app/SKILL.md` on isolated scratch data (skipping destructive, publishing, sending, or root-requiring sub-features as `Unrun (destructive/external side-effect)`).
2. Drive every changed or stale feature live against its `feat.<id>` sub-feature entries and record `Pass`, `Fail`, or `Unrun (<reason>)`.
3. Run **Cleanup** and confirm evidence survives teardown.

## 4. Classify per feature and apply allowed edits

Assign one status per inspected feature:

- **`clean`**: Live drive passed and matches `docs/features/<slug>.md`. Bump `last_verified` to today **only** after observing the passing live drive.
- **`changed`**: Live behavior changed **and** a named commit SHA or approved plan/spec proves the change was intentional. Update `docs/features/<slug>.md` (and `.agents/skills/verify-app/SKILL.md` if launch/drive mechanics changed), re-run the live drive to confirm `Pass`, and bump `last_verified`.
- **`blocked`**: Doctor/Launch failed, or live behavior disagrees with `docs/features/<slug>.md` without intentional-change proof. Leave the feature doc unchanged and escalate the blocker:
  - Inside an `agent-ops` division: record it with `agent-ops brief add --division <short> --severity blocker --title "<repo>: <feature> regression" --body "<observed vs expected + repro>"`.
  - Interactive session: report the failing `feat.<id>`, expected vs. observed output, and exact repro command directly to the operator.

## 5. Validate and summarize

1. Run `agent-practice-docs reindex && agent-practice-docs check --strict` and `just check` if any file under `docs/features/` or `.agents/skills/verify-app/` changed.
2. Emit a per-feature table (`feature`, `actors/surfaces`, `status: clean|changed|blocked`, `evidence/commit`) plus an overall run verdict (`blocked` if any feature is blocked, else `changed` if any changed, else `clean`).
