---
name: maintain-verification-skill
description: Use when running periodic upkeep on a repo's .agents/skills/verify-app/SKILL.md and docs/features/ map, or running read-only post-release verification against a live deployed revision after an authorized install or release without masking regressions. Do not use to fix product code bugs (escalate as blocked), prune agent prose (use prune-agent-prose), or triage overnight systemd or garden alerts (use triage-alerts).
---

# Maintain a project verification skill and feature map

Keep `.agents/skills/verify-app/SKILL.md` and `docs/features/**` accurate as a repository evolves, and verify live deployed revisions after an authorized install or release. Standing division leaders (`<short>:ovr`) or repo maintainers run this loop periodically (for example during weekly gardening or when `agent-practice-docs check` flags stale feature docs) or in **post-release verification mode** when no alert fired after a rollout.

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
2. Emit a per-feature table (`feature`, `actors/surfaces`, `deployed_rev`, `status: clean|changed|blocked`, `evidence/commit`) plus an overall run verdict (`blocked` if any feature is blocked, else `changed` if any changed, else `clean`).

## 6. Post-release verification mode

Run this mode after an authorized install or release (especially when no alert fired) to close the feedback loop on the **live deployed revision** without masking product regressions:

1. **Identify the live deployed revision:** Record the exact revision actually running on the target host or surface (commit SHA, package/artifact version, or deployment receipt — never assume it matches a local working tree `HEAD`). Compare it with the expected released revision; if they differ (stale deploy or partial rollout), classify as `blocked` and escalate.
2. **Check expected outcomes on the live surface:** Using `.agents/skills/verify-app/SKILL.md` and `docs/features/<slug>.md`, run read-only or isolated-scratch checks against the released human-driven and LLM-driven surfaces (marking destructive, publishing, sending, or root-requiring actions `Unrun (<reason>)` — never mutating or restarting live services). Compare the observed outcome signal against the feature doc's expected evidence using scoped, de-identified evidence.
3. **Apply the hard write boundary:** Never edit product source code, production configs, or weaken assertions to make a post-release check pass. If live behavior disagrees with `docs/features/<slug>.md` without intentional-change proof (a named commit SHA or approved spec), leave the feature doc unchanged and classify as **`blocked`**.
4. **Route recurrences through triage:** If a failure or regression recurs on the deployed revision, route it through the owning division's triage path (`triage-alerts` / `agent-ops brief add --division <short> --severity blocker ...`) with the **deployed revision**, a minimal reproduction, and a scoped, de-identified sample of the observed outcome.
