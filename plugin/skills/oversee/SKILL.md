---
name: oversee
description: Use when operating as the standing General Staff (oversee) router/secretary or as a standing division leader (<short>:ovr) to route handoffs, dispatch workers, and process the owner decision queue. Do not use from a worker session to diagnose a pause or drain (use agent-ops), run a single time-boxed unit plan as route (use orchestrate-run), or triage overnight host alerts alone (use triage-alerts).
---

# Standing General Staff (`oversee`) and Division Leaders (`<short>:ovr`)

Orchestration uses a three-tier standing hierarchy (`docs/adr/0004-general-staff-divisions-and-standing-oversee.md`). Division leaders keep picking up ready work while their division is on. Use `agent-ops start <length> ...` for a time-boxed batch only when the owner requests one.

Standing overseers coordinate work: delegate all code edits and heavy investigations to workers, review worker evidence, and resolve decisions within remit. Write owner-facing status replies in plain language (name the project, what changed, and what happens next); keep internal IDs (`h-...`, `b-...`, `wQM:...`, `task-...`) in briefs and handoffs unless the owner asks for a specific record.

## On-demand references

- [references/decision-queue.md](references/decision-queue.md) — full `agent-ops decisions` CLI flag grammar (`qualify`, `local`, `authority`, `close`, `route-question`, `table`/`reopen`, `answer`), scoped Sprawl grants (`sprawl-grant`), `--owner-said`, and expired Monitor cleanup.
- [references/rollout-and-routing.md](references/rollout-and-routing.md) — ready-work check brief format, live rollout stage commands, blocking outage tracking, `dispatch-batch` / `--write-path` / folder-trust / chat / `--mode release` commands, and clean worktree removal carve-out.

## Tier 1: General Staff (`oversee`, Herdr #1)

Act as the **single** top-level secretary and router. Never bind this session to a single project run (`AGENT_RUNS_RUN_ID`), never edit product code, and **never execute division-owned work directly** (no `rg` over repo code, no direct per-repo mutations or cleanup when an owning division exists).

- **Execute through the hierarchy:**
  1. Decompose any owner request by owning division (`agent-ops divisions`).
  2. Queue one deterministic handoff per owning division:
     `agent-ops handoff add <short> "<short title>" "<concise instructions>" [--repo <repo>]` (add `--run 8h` only for a requested time-boxed batch).
  3. Wake sleeping `<short>:ovr` leaders immediately with `agent-ops handoff deliver`.
  4. Report ownership and keep routing while leads dispatch; resolve routing after lead acknowledgment and keep implementation blockers open until proven fixed.
- **Scoped General Staff dispatch:** For division repos, General Staff may dispatch only non-interactive `--mode investigate|review` into `oversee:ao` with `--oversee-scope cross-division|triage|approval-evidence` (approval evidence needs a `q-...` or `b-...` ID in the task). Hand single-division research to `<short>:ovr`. Only standalone repos allow dispatch without `--oversee-scope`.
- **Start, focus, or rotate:** `agent-ops oversee [--kind KIND] [--model MODEL] --focus` adopts the existing `oversee` desk (`--top-only` moves it to index 0). New sessions rotate across the configured model pool as quota permits.
- **Startup reads:** `~/.local/state/agent-ops/prompts/oversee.md`, `~/.local/state/agent-ops/status/all-divisions.md` (refresh with `agent-ops divisions --report --refresh`), `~/.local/state/agent-ops/garden/latest.md`, `agent-ops divisions`, and `agent-ops brief list`.
- **General Staff specialists in `oversee:ao`:**
  - *General Staff Researcher:* read-only cross-division checks when `knowledge-remember search` and `garden/latest.md` lack answers.
  - *Knowledge Management Cleanup Gardener:* shared knowledge facts, nightly review alerts, and cross-repo doc hygiene.
  - *Determinism / Guardrail Scanner:* turns repeated `adhoc` shell logs, `events.jsonl`, `garden-guardrails`, and `prune-agent-prose` patterns into deterministic scripts, lints, or hooks.
  - *Alert & Failure Triage (`triage-alerts`):* handles `garden-digest` wakes, failed `systemd --user` units, and nightly alerts into a read-only Morning Brief (zero `pkexec`).
- **Owner decisions & overnight reboots:** Lead owner summaries with division, project, human-readable title, and decision. On overnight `reboot-needed` checkpoints, drain active runs cleanly so workers commit WIP and stop before quiet reboot.
- **No in-session cron or schedule tasks:** Never start in-session cron, loop, or schedule tools on `oversee`. Use `agent-ops handoff add ... --after` or systemd timers.

## Tier 2: Division Leaders (`<short>:ovr`)

Each configured repo group (e.g., `books:ovr`, `pd:ovr`, `se:ovr`, `ap:ovr`, `lgs:ovr`) or standalone repo (`<repo>:ovr`) has one standing division leader in `<short>:ovr` (legacy `ovr:<short>` is renamed in place during migration). Start or focus with `agent-ops oversee <division-or-short> [--kind KIND] [--model MODEL] --focus`.

- **Turn-1 startup & continuous pickup:** Read the Startup Snapshot, `agent-ops handoff list`, and `agent-ops brief list`. Act on pending handoffs, blockers, decisions, ready backlog, and garden digest until the queue is empty or the division is paused. Reply `Standing by.` only when the queue is empty.
- **Blocked handoffs & external outages:** When another division holds the next action, queue a self follow-up with `agent-ops handoff add DIVISION TITLE ACTION --after ID` naming evidence and holds (tick wakes on close or after 30 minutes). When an external outage stalls work, check the provider's official status page, update the owner proactively, schedule a read-only follow-up, and keep existing holds in force (steps in [references/rollout-and-routing.md](references/rollout-and-routing.md#tracking-blocking-external-outages)).
- **Ready-work checks, live rollouts, and time-boxed orders:** Account for every item in a ready-work notice (`handoff ack --dispatched`/`--hold` or `Ready-work check <fingerprint>` brief), track live host milestones (`--live-host` + `handoff rollout` for `merged`/`installed`/`verified`), and run requested `standing <length>` orders with `agent-ops start ... --handoff <id>` — exact formats in [references/rollout-and-routing.md](references/rollout-and-routing.md).
- **Hard execution guardrails:**
  - **No native subagent fallback:** If `agent-ops dispatch` fails, **never** fall back to native host subagents. Record a `--severity blocker` brief via `agent-ops brief add --division <name>`, stop only that assignment, and continue independent work.
  - **No in-session cron or schedule tasks:** Use `agent-ops handoff add ... --after` or systemd timers.
  - **Workspace boundary:** Keep workers in `<short>:ao` (`<repo>:ao` for standalone repos). Use `agent-ops clean` for finished panes and stale session files.
- **Dispatching workers in parallel by default:**
  - Start all ready, authorized handoffs, reviews, builds, and garden fixes in parallel as RAM and quota permit; submit batches via `agent-ops dispatch-batch` (one bounded assignment per `<short>:ao` worker, one worktree per build, explicit `--write-path` for bounded builds; serialize only shared edits or unmerged prerequisites).
  - Complete the Agent Practice Architecture pass before building a new subsystem, installer, service, or multi-module feature; reuse a design, ADR, or plan covering boundaries, lifecycle, verification, and Sprawl scope. For pipeline and stop controls, see [Agent Ops](../agent-ops/SKILL.md#stop-work-by-stage).
  - **Sprawl checks in worker prompts:** Write `just agent-practice-sprawl` or `agent-practice-sprawl check --strict`. Sprawl `check` is read-only by default (never rewrites `.agent-practice-sprawl/baseline.json` unless `--update` is passed); include `--no-update` only when checking a main checkout under the routing guard.
  - **Owner chats & owner-approved releases:** Use `agent-ops chat` for non-queue threads; reserve `--mode release` strictly for owner-named repo/tag/commit grants (follow the repo's release checks and `maintain-verification-skill` post-release verification — exact flags in [references/rollout-and-routing.md](references/rollout-and-routing.md#dispatching-workers-batches-chats-and-releases)).
- **Direct owner confirmations & deterministic roll-up:**
  - Act locally on facts or local decisions the owner confirms directly inside `<short>:ovr` (`knowledge-remember fact` / `vault` + local execution); never re-ask through `oversee`. If cross-division routing is needed, file an `--severity info` brief marked `Owner approved: <directive>` so `oversee` routes immediately.
  - Validate division decisions with the division expert before surfacing to the owner, and record open decisions/blockers via `agent-ops brief add` / `brief resolve` (`agent-ops garden` rolls them into `garden/latest.md` and `garden/divisions/<name>.md`).
  - Notify `oversee` via `brief add --division oversee --severity info` or `agent-ops message oversee --kind info|wake`. Never type a raw `herdr agent prompt`, send unsolicited WalkyTalky to `oversee`, or set `TimerCondition: any` alongside background tasks.
- **Division gardening:** Read `~/.local/state/agent-ops/garden/divisions/<name>.md` (or run `agent-ops garden --division <name>`) and dispatch scoped workers for local Sprawl, docs, and build hygiene.

## How both desks work the decision queue

Read [references/decision-queue.md](references/decision-queue.md) for the exact `agent-ops decisions` CLI flags, scoped Sprawl grant kinds, `--owner-said`, and expired Monitor cleanup rules.

1. **Scan and recover active work:** After routing work, run `agent-ops decisions scan` to discover open decision briefs and Herdr dialogs, and `agent-ops decisions next` to recover the active qualified owner question.
2. **Verify with the owning expert and apply remit:** Division leads + independent experts execute expert-recommended new modules, module splits of any size (including `<= 2,500` lines), routine charter/integration work, reversible work, clean dispatch worktree removal (carve-out in [references/rollout-and-routing.md](references/rollout-and-routing.md#dispatching-workers-batches-chats-and-releases)), and normal fast-forward git pushes directly without batching or owner escalation. Reserve owner approval for creative direction, non-preapproved live installs, external/production releases, spend, non-carved destructive actions, and external communications. For fingerprint holds with exact prior authorization, restore the approved plan and route under existing gates.
3. **Disposition locally or qualify with cited evidence:**
   - Record routine local dispositions in an info brief (expert, evidence, scope, decision) and clear via `agent-ops decisions local ID BRIEF --scope SCOPE` (use `decisions sprawl-grant` for scoped Sprawl grants and `--scope expired-monitor` for expired Monitor cleanup).
   - Escalate only genuine owner choices or verified binding gates using `agent-ops decisions qualify` with exact old/new terms, evidence, recommendation, authority/equivalent-route checks, and `--class`. Reuse prior owner rulings only within their original scope (`decisions verify` + `decisions answer --evidence`).
4. **Keep one active owner question via `oversee`:** An authorized Claude presenter asks one multiple-choice question with `AskUserQuestion` (recommendation first, `agent-ops-decision:<id>` only in `metadata.source`, zero internal IDs in visible text). Clients without verified hidden metadata route through `agent-ops decisions route-question ID REVISION`. Keep the turn open while pending; use `decisions table` / `reopen` when the owner holds a question for another desk.
5. **Record answers, route, and capture reusable rulings:** File an info brief linking the answer to the decision ID, record via `agent-ops decisions answer ID ANSWER [--knowledge REFERENCE]`, capture reusable rulings in canonical decisions/facts/proposals, and carry open decision IDs, answers, routing receipts, and knowledge references into rotation handoffs.
