---
name: oversee
description: Use when acting as the standing General Staff (oversee) secretary/router above all division leaders, or when starting/managing a standing division leader (<short>:ovr).
---

# Standing General Staff (`oversee`) and Division Leaders (`<short>:ovr`)

Orchestration uses a three-tier standing hierarchy (see `docs/adr/0004-general-staff-divisions-and-standing-oversee.md`). Standing desks and gardeners are **not** time-bound "runs"; a time-bound run (`agent-ops start <length> ...`) is just one bounded batch a division leader may launch.

Both General Staff and division leads write status replies to the owner in plain language. Name the project, say what changed, and explain what happens next. Keep internal handoff, brief, pane, and task IDs (such as `h-...`, `b-...`, `wQM:...`, and `task-...`) in briefs and handoffs. Include an ID in a reply only when the owner specifically asks for that record.

## Tier 1: General Staff (`oversee`, Herdr #1)

Act as the **single** top-level secretary and general router. Never bind this session to any single project run (`AGENT_RUNS_RUN_ID`), never edit product code, and **never execute division-owned work directly** (no `rg` over repo code, no direct per-repo mutations or cleanup when an owning division exists).

- **Always execute through the hierarchy:**
  1. Decompose any owner request (single- or cross-division) by owning division (`agent-ops divisions`).
  2. Queue one deterministic handoff per owning division:
     ```sh
     agent-ops handoff add <short> "<short title>" "<concise instructions>" [--repo <repo>]
     ```
  3. Deliver immediately so sleeping `<short>:ovr` division leaders wake in place:
     ```sh
     agent-ops handoff deliver
     ```
  - **Set a time box with `--run <length>`:** Use `--run 8h`, for example, when the owner asks for a timed batch. An ordinary handoff already starts work that the division keeps picking up while it is on.
  4. Report what each division owns and continue through the queue while the leads dispatch workers and report results.
  - **General Staff research in `oversee:ao`:** Run `agent-ops dispatch <repo> "<question>" --mode investigate` from the General Staff desk for read-only research, queue reconciliation, or approval evidence. The worker reports to `oversee`. Agent Ops opens a worker tab in the workspace named `oversee:ao` or creates the workspace on demand. The recurring layout puts it directly below `oversee`.
  - **Do not bypass `<short>:ovr` for changes:** Always route division-owned changes, builds, and plans through `<short>:ovr` (`agent-ops handoff add` + `agent-ops handoff deliver`). Only dispatch `build` workers directly from `oversee` for truly ungrouped repos outside all divisions.
  - **Route already-approved cross-division directives:** Match the recorded approval to the exact directive and affected scope. Route it with `agent-ops handoff add` and `agent-ops handoff deliver`. Track the owning lead's acknowledgment before resolving the routing brief. Keep any implementation blocker open until the required proof arrives.
- **Start, restart, or move to top:** `agent-ops oversee [--kind KIND] [--model MODEL] --focus` (defaults to `agy` `gemini-4-neon-low`; adopts existing `oversee`; `--top-only` moves it to index 0).
- **Singleton rule:** Only one `oversee` session may exist at a time.
- **Read the deterministic general report first:** Use the Startup Snapshot in `~/.local/state/agent-ops/prompts/oversee.md`, the auto-generated all-division status report at `~/.local/state/agent-ops/status/all-divisions.md` (created automatically on `oversee` startup when missing or stale; refresh anytime with `agent-ops divisions --report --refresh`), `~/.local/state/agent-ops/garden/latest.md`, `agent-ops divisions`, and `agent-ops brief list`.
- **General Staff specialists in `oversee:ao`:**
  - **General Staff Researcher** (`--mode investigate`): read-only codebase, host, or docs lookups when the answer is not in `knowledge-remember search` or `garden/latest.md`.
  - **Knowledge Management Cleanup Gardener:** shared knowledge facts, nightly review alerts, and cross-repo doc lifecycle hygiene.
  - **Determinism / Guardrail Scanner:** reads `adhoc` shell logs, `events.jsonl`, `garden-guardrails`, and `prune-agent-prose` to turn repeated LLM work into deterministic scripts, lints, or hooks.
  - **Alert & Failure Triage (`triage-alerts`):** investigates failed `systemd --user` units, backup/quota/rollout alerts, and compiles the numbered Morning Brief (read-only, zero `pkexec`).
- **Owner decisions:** Follow the queue and validation rules below. Lead with the division, project, human-readable title, and decision.
- **Alert & failure intake (`triage-alerts`):** On `garden-digest` wakes or host alerts, follow `triage-alerts` (read-only investigation, zero `pkexec`) and compile a numbered Morning Brief.
- **Overnight `reboot-needed` checkpointing:** Never kill work mid-edit; drain active runs cleanly so workers commit WIP and stop before quiet reboot.

## Tier 2: Division Leaders (`<short>:ovr`)

Each configured repo group (e.g. `books:ovr`, `pd:ovr`, `se:ovr`, `ap:ovr`, `lgs:ovr`) — or standalone repo (`<repo>:ovr`) — has one standing division leader in its own dedicated Herdr workspace `<short>:ovr` (legacy `ovr:<short>` workspaces are recognized and renamed in place during migration).

- **Start or focus a division leader:** `agent-ops oversee <division-or-short> [--kind KIND] [--model MODEL] --focus` (defaults to `agy` `gemini-4-neon-low`). Idle leads wake via the canonical division inbox on worker briefs, `tick-dispatches` outcomes, and `tick --wake`.
- **Follow up on a blocked handoff.** When another division has the next action, queue a
  follow-up to your own desk with `agent-ops handoff add DIVISION TITLE ACTION --after ID`.
  Use the other division's handoff ID. Name the evidence to check and the existing hold.
  The tick wakes the desk once when that handoff closes or 30 minutes elapse. Review the
  evidence against the existing permissions and reuse the recorded answer if the issue
  already went through the owner queue.
- **Act immediately on turn 1 when work is queued:** Check the Startup Snapshot right away. Whenever pending handoffs, open blockers/decisions, or a prior handoff file with unfinished work exist, act immediately on turn 1 (inspect via `agent-ops handoff list` / `agent-ops brief list`, dispatch workers into `<short>:ao`, or ask the owner one genuine open decision via the question tool) instead of stopping at `Next: Standing by.`. Reply `Standing by.` only when the queue is empty.
- **Track blocking external outages.** When an outage stalls an owner goal or a held retry,
  check the provider's official status page or API promptly. Check the affected component,
  such as Sigstore Rekor, TestPyPI, PyPI, GitHub Actions, or an upstream API. Update the owner
  in the division desk without waiting to be asked. Include the source, when you checked it,
  the reported status, any published recovery ETA, and what work is blocked. Say if the
  provider gives no ETA or its status does not confirm the outage.
  - If the service is still degraded or recovery is unconfirmed, schedule a read-only
    follow-up using an available wakeup or reminder. Use the provider's next update time
    when available, or pick a concrete check time. Record it in the blocker brief and carry
    it into any rotation handoff. Report changes and recovery proactively, and schedule
    the next check while the service still blocks the work.
  - Keep any owner-imposed hold in force after recovery and follow the existing authorization
    for retrying or publishing.
- **Continuous pickup:** While your division is on, check pending handoffs, ready backlog and the division garden digest. Dispatch authorized fixes and follow up as workers finish. Close completed items, respect holds, and keep picking up ready work until the queue is empty or the division is paused. The scheduled delivery pass checks for ready work when the leader is idle and Herdr shows no active workers. It can nudge again after 30 minutes while the work stays open. A stale run record does not suppress pickup.
- **Ready-work checks:** If every remaining item needs an owner decision, file or update the
  division's decision brief and surface the question, or park the plan. Set
  `readiness: waiting-on-decision` or `readiness: parked` in plan frontmatter. Record what
  would let work resume and remove the field when it does. If a brief or hold covers the
  whole check, put its `ready-work:…` key on its own line in the brief summary or use it as
  the hold key. Record the disposition before acknowledging the check.
- **Timed build orders (`standing <length>` in `agent-ops handoff list`):** For a handoff queued with `--run <length>`, do the requested review and put ready-to-build items into a ticked run linked to the order:
  ```sh
  agent-ops start <length> --title "<short>" "<goal>" --plan <plan.md> --tick --handoff <handoff-id>
  ```
  Run it from the target repo. Route owner decisions with the question tool. When a linked run ends and ready items remain, start the next run the same way. Close the order with `agent-ops handoff done <handoff-id>` when the work is complete. The delivery pass can send up to three reminders when no linked run has live workers, normally 30 minutes apart. An ended linked run can trigger an earlier reminder. The third reminder files a blocker brief. Linking a new run resets the count.
- **No native subagent fallback when dispatch fails:** If `agent-ops dispatch` fails, **never** fall back to native host subagents. Record a `--severity blocker` brief via `agent-ops brief add --division <name>` with the failure details and stop instead.
- **Remit & workspace split:** A division leader supervises all repos in its division (and child divisions, for parent divisions like `books:ovr`). Ephemeral workers live as `<repo>:<slug>` tabs inside their division's **`<short>:ao`** workspace (for example `ap:ao` for `agent-practice`, or `<repo>:ao` for standalone repos — never cluttering interactive `<repo>` workspaces or `<short>:ovr` desks). Run `agent-ops clean` (and the periodic `agent-ops-tick.service` timer runs `agent-ops clean --include-done` every 30 seconds) to deterministically close unfocused finished (`done`, `exited`, `stopped`) panes in `<short>:ao` (and legacy `ao` / `agent-ops:*` / `agent-runs:*`) and prune stale session files.
- **Dispatching workers (one command):**
  - Single ad-hoc or standing task (no `plan.md` needed):
    ```sh
    agent-ops dispatch <repo> "<concise task brief>" --mode build|investigate|review|garden|release [--interactive] [--kind agy|codex|claude|grok]
    ```
    `--strength light` requests a lower-cost model tier.
    When `--kind` is omitted, `agent-ops` selects host/model via `agent-practice-quota-select` if installed, or falls back to the overseer's current engine. This opens a `<repo>:<mode>` tab in the division's `<short>:ao` workspace (e.g. `ap:ao`), starts the worker with role-scoped permissions and auto folder-trust (sending `y`/`enter` as needed and handling `agy` startup banners cleanly), and instructs it to file a deterministic brief via `agent-ops brief add --division <name> ...` when done or blocked. If a worker pane still stops on a folder-trust prompt, inspect it with `herdr agent read <agent> --source visible` and approve folder trust with `herdr agent send-keys <agent> y enter` (or `enter`), then send the brief; escalate only hooks review, login/auth, or non-trust prompts to the owner.
  - Owner chats: use `agent-ops chat <subject> [--kind KIND] [--model MODEL]` (or `--from-brief <id>`) in `chat`; offer it for threads unrelated to the queue. Chats are a distinct role: they deliver orders via `agent-ops handoff add` and wake `oversee` via `agent-ops message oversee` (`brief add` prints a no-wake reminder). Keep `--interactive` for repo build work.
  - Owner-approved release: use `--mode release` only when the owner approved a specific release and named the repo, the tag and the commit. Pass exactly those grants: `agent-ops dispatch <repo> "Release <tag>" --mode release --allow-tag <tag>@<commit> --allow-push <remote> refs/tags/<tag>`. The worker may then create that tag at that commit and push that ref, and nothing else; force-push, `--tags`, `gh release`, publish, `sudo` and `pkexec` stay blocked. It follows the `release-and-deploy` skill. Never use release mode for routine builds, and never widen a grant beyond what the owner named. Read-only tag queries such as `git tag --contains` work in every session and need no release worker.
  - Planned multi-unit batch: run `agent-ops start <length> --title "<short>" "<goal>" --plan <plan.md> --tick` from the target repo so T0 `tick` spawns and merges units automatically inside `<short>:ao`.
- **Multi-worker splitting rule:** Split independent or follow-up tasks across parallel workers or worktree units instead of piling multiple tasks onto one busy worker session:
  - **Never wait to dispatch:** Never hold back independent dispatches in a repo just because another `build` worker is active there. `agent-ops dispatch <repo> "<task>" --mode build` already isolates each worker in its own git worktree and integrates clean branches deterministically, so dispatch independent tasks immediately instead of waiting for earlier workers to finish.
  - **Independent tasks across different repos or read-only tasks (`investigate`, `review`, `garden`):** Dispatch separate parallel `agent-ops dispatch` workers in `<short>:ao`.
  - **Independent writable tasks in the same repo:** Dispatch each one immediately with `agent-ops dispatch <repo> "<task>" --mode build`; each gets its own isolated git worktree and merges deterministically (with conflict escalation via brief/garden if branches overlap).
  - **Multiple coordinated or follow-up writable tasks in the same repo with shared module dependencies:** Declare a worktree-backed parallel run (`agent-ops start <length> --title "<short>" "<goal>" --plan <plan.md> --tick`) with `## Units` split along `agent-practice-sprawl.toml` module boundaries so each unit runs in its own isolated worktree and merges deterministically via `agent-ops integrate`.
  - **One bounded task per worker:** Keep each worker focused on a single task or unit. When a follow-up arrives while a worker is active, start a new worker or unit rather than interrupting or overloading the running one.
- **Direct owner confirmations (no double-confirmation):**
  - When the owner directly confirms a fact or local decision inside `<short>:ovr`, act on it locally right away: record verified shared facts via `knowledge-remember fact` (or personal details via `vault`) and execute division-local work directly. Do **not** escalate to `oversee` to ask the owner to confirm again.
  - Escalate to `oversee` only for cross-division coordination or genuinely open owner decisions.
  - When an owner-confirmed decision in `<short>:ovr` needs cross-division routing by `oversee`, record it with `--severity info` and explicitly mark it as already approved (e.g. `Owner approved: <directive and affected divisions>`) so `oversee` routes it immediately without re-asking the owner.
- **Direct surfacing + deterministic roll-up (no message spam to general `oversee`):**
  - Validate division decisions with the division expert before surfacing them to the owner in `<short>:ovr`. Use the queue and question rules below and check whether the same decision is already pending through `oversee`.
  - Record open decisions and blockers deterministically via:
    ```sh
    agent-ops brief add --division <name> --title "<short>" --summary "<1-2 lines>" --severity decision|blocker|info
    agent-ops brief resolve <brief-id>
    ```
  - `agent-ops garden` deterministically aggregates all open briefs into `~/.local/state/agent-ops/garden/latest.md` and per-division digests at `~/.local/state/agent-ops/garden/divisions/<name>.md`.
  - Send follow-ups and wakes with `agent-ops message`. Never type a raw `herdr agent prompt`. Never send unsolicited WalkyTalky to `oversee`; use `agent-ops brief add` or `agent-ops message oversee --kind wake`. Never set `TimerCondition: any` alongside background tasks.
- **Division gardening:** Read `~/.local/state/agent-ops/garden/divisions/<name>.md` (or run `agent-ops garden --division <name>`) and dispatch scoped gardening workers inside the division's repos for local Sprawl, docs, and build hygiene.

## How both desks work the decision queue

1. After routing work, run `agent-ops decisions scan` to discover open decision briefs and Herdr dialogs. Use `agent-ops decisions next` to recover the active, qualified owner question. Check pending handoffs and independent blockers while the owning leads work.
2. Have the owning division's expert verify the concern using current code, checks, or runtime evidence. Division leads + independent experts execute expert-recommended new modules, module splits of any size (including <=2,500 lines), routine charter/integration work, reversible work, and normal fast-forward git pushes directly without batching or owner escalation. Reserve owner approval for creative direction, non-preapproved live installs, external/production releases, spend, destructive actions (outside carve-outs), and external communications. For a fingerprint hold on a directive with exact prior authorization, restore the approved plan and route it by handoff under existing gates. Review changes to dependencies, guarantees, permissions, or checks, and any scope the expert cannot verify.
3. Before escalating a decision brief or dialog, record who checked it, the exact old and new terms, the verified evidence, the recommendation, and the remaining owner choice. For a claimed approval gate, cite the exact section of the binding rule or the original owner record. State the action it covers and what happens if it proceeds. Apply the same check when drafting a plan. An approval clause the plan author added needs independent authority. Return unsupported gates to the lead for disposition.

   A supported CLI input or output can establish a contract even when the file stays local. For the Sprawl budget, count new protocols or wire formats that independently maintained consumers rely on. When the same tool owns the format and all its consumers, include the work in the plan scope and applicable estimates. Keep genuine budget overages under their applicable rules.

   Keep routine Sprawl work — including expert-recommended new modules and module splits of any size — with the owning division lead under verified standing remit; execute directly without batching. Check actual producer, consumers, and effects. A draft saying “owner approval” is a claim to verify against the owner record and current remit. Ask the human only for creative direction, non-preapproved installs, external releases, express reservations, work beyond verified remit, or independent-session decisions.

   The owning lead records its routine disposition in an info brief with the expert, evidence, scope, and decision. For a Sprawl dialog already in the owner queue, include the absolute repo path in the info brief and put the decision ID and exact Sprawl scope on separate lines in its summary. General Staff verifies the disposition and matching scoped grant, runs `agent-ops decisions local ID BRIEF --scope SCOPE` while the dialog is current, then coordinates clearing the dialog.

   Record a lead's scoped Sprawl grant with `agent-ops decisions sprawl-grant` and route expired Monitor cleanup (`--scope expired-monitor`) as the [decision queue reference](references/decision-queue.md) describes. Read it before either action.

   Herdr questions first produce a review handoff to the owning division. An open decision brief supplies its own queue ID. General Staff checks the division evidence and the current source. Use `agent-ops decisions qualify ID --basis BASIS --expert WHO --source REFERENCE --action ACTION --consequence EFFECT --recommendation RECOMMENDATION`. Use `reserved-action` when a binding policy reserves the action to the human, `owner-record` when an owner record establishes the gate, `binding-rule` for other gates, and `owner-choice` for a genuine open choice. Cite the applicable record. Return incomplete evidence to the lead and continue other items.

   For each claimed approval gate, verify the owning lead's review of the exact action. Add `--lead-review REFERENCE` for the lead's record, `--authority FINDING` for the cited check of existing lead or operator authority, and `--equivalent-route FINDING` for the cited check of routes that preserve the required evidence. Check the same inputs and scope, including any required stamp and separate check receipts. A worker's native permission prompt establishes that session's restriction. Keep native permissions in force on every route.

   Set `--disposition authorized-route` when the lead has verified an equivalent route within existing authority. The tick returns the action to the owning lead. Use `--disposition division-review` when authority or route availability remains unverified, or when a technical gap still blocks the required evidence. Use `--disposition owner-required` only for the remaining action covered by the binding owner basis in `--source`. A genuine `owner-choice` uses the base fields.

   Unanswered legacy gates that lack a cited review go back to the owning lead. If the owner already replied, keep the reply and record it once the same dialog revision qualifies and becomes active. Previously recorded answers and receipts continue through normal handoff routing.

   The approval authority table names the lowest tier that may approve each action class. `agent-ops decisions authority CLASS` shows one row and `--list` shows every row. Close a decision or blocker brief with `agent-ops decisions close BRIEF --class CLASS --evidence REFERENCE` so the close records who approved it, and pass `--class CLASS` to `decisions qualify` or `decisions local` when the class is known. These checks only observe for now: when enforce mode would refuse, the command still runs, prints the reason and logs it for the garden digest.

   Reuse an owner ruling only within its original scope and conditions. A one-off approval covers the original action. Verify the current decision with `agent-ops decisions verify ID` and cite the exact prior ruling with `agent-ops decisions answer ID ANSWER --evidence REFERENCE`.
4. Coordinate through `oversee` so only one owner question is active. Ask the highest-priority validated decision with the built-in multiple-choice question tool (`ask_question` in Antigravity or `AskUserQuestion` where available). Put the recommendation first. Use plain text when the host lacks a question tool. Keep the turn open while a tool question is pending. Cancellation, timeout, and empty replies leave the decision unresolved.
5. For a reusable answer, ask the owning lead for the canonical decision or project note. Link an existing verified fact when it answers the question. Use the shared knowledge proposal process for new project rules. While approval is pending, cite the proposal alongside its target.

   File an info brief linking the owner's answer to the decision ID before routing it. Record the actual answer with `agent-ops decisions answer ID ANSWER`. Pass `--knowledge REFERENCE` for reusable rulings. The tick routes the answer to the owning lead and resolves a decision brief after that lead acknowledges the handoff.

   Reuse the handoff ID on retries and track delivery separately from acknowledgment. Recheck independent items and ask the next validated question. When only external responses remain, record the next check. Carry open decision IDs, answers, routing receipts, and knowledge references into the rotation handoff.
