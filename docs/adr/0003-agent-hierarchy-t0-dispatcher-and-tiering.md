---
kind: decision
status: proposed
date: 2026-12-06
last_verified: 2026-12-06
---

# Adopt a Bridge agent hierarchy with T0 watch, Standing Orders, and role hooks

## Agent Index

- **Kind:** decision
- **Status:** proposed
- **Read when:** designing parallel run orchestration, choosing model tiers or escalation triggers, configuring Standing Orders, or adding role-scoped hooks in `scope_gate.py`.
- **Search terms:** agent hierarchy, Bridge, Captain, XO, Chief Engineer, T0 watch, dispatcher, Standing Orders, Decision Brief, session role, model tiers, escalation rubric, liveness-idle, Book Workbench.

## Context

In the December 5–6 Book Workbench overnight pilot (`r-20261205-2356-bc6c`), the run stopped at 00:57 Eastern — six hours before its 07:00 deadline — while roughly 34 `Proposed` backlog items remained in `docs/issues/`. Three structural gaps compounded:

1. **No deterministic refill loop:** `agent-runs` tracks claims, leases, and merges, but advancing the queue depended on a live session manually polling `agent-runs status`, running `integrate`, and calling `spawn`. Once the last worker exited, nothing ran to advance the run.
2. **No Standing Orders or delegated XO authority:** `agent-runs start` took only a one-line goal. Without standing orders specifying what to do when `Accepted` units finish (and because `units init` holds all edits when a plan changes until a human replies `approve`), an agent had no safe path to pick up authorized backlog work.
3. **No separation between operations and technical integrity:** Putting throughput ("keep the queue moving") and architecture integrity ("keep the plant sound") in one Coordinator creates a conflict of interest, and running a standing frontier (T3) model in that seat wastes quota on clerical routing.

## Decision

Adopt a plain-English **Bridge** hierarchy for `agent-practice-runs` that pairs a **deterministic T0 Automated Watch** (timer-driven primary trigger + detached hook triggers) with **separate Operations (XO) and Technical Authority (Chief Engineer)** officers, bound by **Standing Orders** and enforced mechanically by **session-bound role gates**. Keep Completed Staff Work (executive Decision Brief with drill-down pointers on demand) and VSM functional separation; drop military roleplay and consensus committees.

### 1. The Bridge (roles and authority)

Canonical role enum across `units.json`, `run.json`, `SessionState`, and hooks: `xo | chief-engineer | researcher | worker | reviewer`.

| VSM | Role | Authority & natural bias | Model tier | Write boundary |
| --- | --- | --- | --- | --- |
| **S5** | **Captain (Owner)** | Sets mission, taste, Standing Orders, and irreversible calls (rev 4–5). Listens to officers and breaks deadlocks. Does not grind through details once satisfied with arrangements, but dives deep on demand via Decision Brief pointers. | Human | Final authority |
| **S3-ops** | **XO — Operations** *(2nd in command)* | Runs the watch under Standing Orders: unit slicing, worker allocation, backlog refill, schedule, and Decision Brief. **Has the conn** on reversible operational calls (rev 0–2) whenever the Captain is not actively steering. Natural bias: throughput and momentum. Spawns a sub-coordinator only above ~5–7 *interlocking* streams. | **T2-light** routine; **T2-build** for XO judgment calls | Plans, `units.json`, ledger, Decision Briefs; **no product code writes** |
| **S3-tech** | **Chief Engineer — Technical Authority** *(3rd in command; stateless role, parallelizable)* | Owns the plant: architecture, module boundaries, ADRs, hard root-cause diagnosis, and merge/review standards. **Independent voice** — can call an engineering stop or veto an unsound change; XO cannot silently overrule them. Because the role is a set of rules and hooks rather than one standing seat, multiple Chief Engineers can run in parallel (across units, or as a blind 3-model panel on rev 4–5 calls with dissent surfaced to the Captain). | **T2-build** first → escalates to **T3** on rev ≥ 3 or high complexity | Consult rulings, engineering stops, review memos; **no direct product code writes** unless assigned a T3 build unit |
| **S4** | **Intel / Recon (`researcher`)** | Codebase and external recon; closes factual unknowns on `Proposed` items before they reach the Captain. Read-only; completes via ledger/Finding Memo without requiring an `integrate` merge commit and without consuming write-worker slots. | **T1 / T2** → escalates to **T3** for high-complexity discovery | Read-only (scratch / Finding Memos only) |
| **S2** | **T0 Watch (Dispatcher)** | **Replaces LLM status-polling managers.** Deterministic `agent-runs tick` running as a named sessionless T0 integrator under a per-run `tick.lock`: runs `integrate`, refills ready units, enforces consult gates, and wakes the right officer on state transitions. Primary trigger is a periodic timer; hooks only fire detached nudges. | **T0** (script/timer/hooks) | Ledger, claims, run state, integration merges |
| **S1** | **Crew (`worker` + `reviewer`)** | Ephemeral single-writer worktrees executing bounded units; cross-family Reviewer checks full closure packets against acceptance criteria before merge. | Workers: **T1 / T2-light / T2-build / T3** (by rubric); Reviewer: **T2 / T3** cross-family | Own unit worktree and declared modules only |

*Deferred off-hot-path role (Phase 5+):* **Inspector (Auditor, S3\*)** — periodic rework/hook/escalation review, rule sunsets, and Captain-intervention defect logging.

### 2. Standing Orders and delegated approval

Every run — daytime or overnight — may carry a **Standing Orders** block bound to the owner-authorized plan revision (`plan_sha`):

1. **Delegated `Proposed` refill (additive auto-approval):**
   - `allow_proposed_up_to_rev` uses an explicit disabled sentinel (`None` / `"none"`, never `0`, because `0` is a valid reversibility level).
   - When enabled, additive `units init` may auto-approve newly added `Proposed` units **only** when all five hold: (a) existing approved rows are untouched, (b) the new unit's `irreversibility` is classified independently (unknown risk goes to discovery or the Captain; XO cannot self-grade downward), (c) `irreversibility <= allow_proposed_up_to_rev`, (d) no hard stop is violated, and (e) a favorable Chief Engineer consult ruling is recorded for `(unit, plan_sha)` before spawn.
   - Any change to authorization-relevant fields (modules, role, reversibility, check) invalidates prior completion (`done`) and consult rulings.
2. **XO authority ceiling:** Single canonical worker cap (configured in Standing Orders, defaulting to `MAX_WORKERS`), max T3 consults, and max reversibility the XO may authorize unilaterally (default: 2).
3. **Hard stops:** Actions that always wait for the Captain (default: rev 4–5, taste/UX direction changes, external pushes/releases, ADR/doctrine edits).

**Decision Brief format (Completed Staff Work):** One scannable table of items needing Captain sign-off — each with a recommended default, 1-line rationale, Chief Engineer note (if any), and drill-down links — so the Captain can reply "approve all except #4" or dive deep into any single item.

### 3. Tier selection and escalation rubric

Tiers are abstract capability levels in the ADR; concrete model bindings live in `~/.config/agent-runs/config.toml` under `[tiers]` (e.g., as of 2026-12-06: `T1` = Haiku/Luna/Hydrogen, `T2-light` = Terra/Sonnet, `T2-build` = Opus/Neon/Sol/Grok, `T3` = Astra/Fable/Carbon). Pure tier-resolution types `(kind, cli_args)` live in `agent_runs.base` so `rules`, `workers`, and `cli` share them without `may_import` cycles.

Always **try T2-build first** for implementation and non-trivial investigation, and escalate to **T3** on objective triggers:

- **Direct T3 start only when ≥ 1 holds:** (a) irreversibility ≥ 4, (b) cross-repo interface change touching ≥ 2 repos or ≥ 3 modules with no existing spec, or (c) owner explicitly sets `tier=T3`.
- **Escalation triggers (T2-build → T3):** (1) 2 design/logic failures (ignoring lint/style/infra flakiness), (2) high-complexity discovery stall (`no-progress`/`repeat-call`/`ping-pong` or cross-module `agent-runs need`), (3) ADR or acceptance-criteria collision, or (4) irreversibility = 3 (requires T3 Chief Engineer consult and independent cross-family T3 review before merge).
- **Two-step escalation ladder:** Bounded **T3 Consult** first (clean-context diagnosis or design ruling, then hand back to T2-build) → **Full T3 Build** only if the Chief Engineer recommends it or the T2-build follow-up still fails.

### 4. Session-bound role gates and hooks

Role authority is enforced **at each operation** (`consult`, `block`, `unblock`, `spawn`, `resume`, `integrate`) and bound to recorded state (`run.json` officer slots + `SessionState` + approved `Unit.role`), **not** trusted from environment variables alone. Hooks remain fail-open on crash (never `failClosed`):

- **`PreToolUse` (`scope_gate.py`):**
  - `xo`: reads, `agent-runs` commands, and writes to plans/ledger/Decision Briefs only; denied product code, tests, `docs/adr/`, or `git push`/deploy.
  - `chief-engineer`: reads, diagnostics/tests, `consult record`, `units block`; denied direct product code edits (unless assigned a T3 build unit) or altering Standing Orders. `unblock` on consult/engineering blocks is restricted to the recorded Chief Engineer or owner.
  - `researcher`: read-only execution and Finding Memos in scratch/report paths; denied tracked repo writes or `git commit`.
  - `worker`: existing single-writer worktree + declared-module gate.
  - `reviewer`: read + test runs + Review Verdicts; denied product code edits.
- **`PostToolUse` & `Stop` (`hook.py`):**
  - Worker `PostToolUse` (`agent-runs units done`) / `Stop` spawns `agent-runs tick` **detached** (`start_new_session=True`, debounced) *after* session/run locks release.
  - XO `Stop` hook honors `stop_hook_active`, caps retries (`WRAP_BLOCKS`), never blocks when workers/consults are in flight, when draining, when expired, or when a veto/unavailable officer blocks progress, and blocks only when the reply names a concrete runnable command.
  - `hook.py` (not pure `decide.py`) bridges stall `Decision` events into the ledger for T0 `tick`.

### Considered options

- **Dedicated LLM "manager agents" polling worker status:** Rejected. Burns quota waiting on builds; timer-driven T0 `tick` + detached hook nudges replace polling at zero token cost.
- **Single Coordinator owning both throughput and architecture:** Rejected. Creates a conflict of interest under deadline pressure. Splitting XO (ops) and Chief Engineer (tech) gives independent checks and balances.
- **Pre-approved gated rows only (no additive Standing Orders refill):** Considered and respected (strictest anti-scope-creep guarantee), but rejected as the sole path because it requires the Captain to pre-classify every `Proposed` item before stepping away. Additive Standing Orders auto-approval paired with independent risk classification and a mandatory Chief Engineer consult ruling preserves safety while letting overnight runs stay productive.
- **Passing resolved tiers from `cli` into `tick` vs. pure tier types in `agent_runs.base`:** Chose `agent_runs.base` so `rules`, `workers`, `hook`, and `cli` share one typed contract without plumbing parameters through every layer or violating `may_import`.

## Consequences

- **Implementation target:** [The T0 watch, Standing Orders, and role-hooks plan](../plans/2026-12-06-t0-dispatcher-and-backlog-refill.md) specifies the four implementation phases plus the Phase 5+ deferred items.
- **Charter amendment required before Phase 1 code:** ADR 0002's seven-module split stays intact, but `agent-practice-sprawl.toml` must charter new files (`dispatch.py`, `standing_orders.py`) and adjust tight module budgets (`agent_runs.cli` has 181 lines of headroom; `units.py` is already at 849 lines).
- **Backward compatibility:** Existing 6-column unit tables and approved `units.json` files must load cleanly without tripping the plan-approval hash.

## Supersedes / Superseded-by

- **Supersedes:** None (builds on [ADR 0002](0002-split-agent-runs-into-seven-modules.md)).
- **Superseded-by:** None.
