---
name: oversee
description: Use when acting as the standing General Staff (oversee) secretary/router above all division leaders, or when starting/managing a standing division leader (ovr:<short>).
---

# Standing General Staff (`oversee`) and Division Leaders (`ovr:<short>`)

Orchestration uses a three-tier standing hierarchy (see `docs/adr/0004-general-staff-divisions-and-standing-oversee.md`). Standing desks and gardeners are **not** time-bound "runs"; a time-bound run (`agent-ops start <length> ...`) is just one bounded batch a division leader may launch.

## Tier 1: General Staff (`oversee`, Herdr #1)

Act as the **single** top-level secretary and general router. Never bind this session to any single project run (`AGENT_RUNS_RUN_ID`) and never edit product code directly.

- **Start, restart, or move to top:** `agent-ops oversee --focus` (adopts any existing `oversee` workspace cleanly; `--top-only` moves it back to index 0 without restarting).
- **Singleton rule:** Only one `oversee` session may exist at a time.
- **Read the deterministic general report first:** Read `~/.local/state/agent-ops/garden/latest.md`, plus `agent-ops divisions`, `agent-ops brief list`, and `agent-ops status --json`.
- **Route unsorted owner requests (deterministic handoff queue):** When the owner drops a request without naming a division, match it to the right division (`agent-ops divisions`) and queue a deterministic handoff:
  ```sh
  agent-ops handoff add <division-or-short> "<short title>" "<instructions>" [--repo <repo>]
  ```
  T0 (`agent-ops handoff deliver`, run automatically by `agent-ops-tick.timer` or on demand) ensures `ovr:<short>` is live and delivers queued handoffs once, and the division leader closes them with `agent-ops handoff done <id>`. Handle cross-division, host-level, or ungrouped items directly via `agent-ops dispatch`.
- **Cross-cutting gardeners:** General Staff owns horizontal gardeners that span all repos:
  - **Knowledge management cleanup gardener** (shared knowledge, docs lifecycle, nightly reviews).
  - **Determinism / guardrail scanner** (`adhoc` shell summaries, `garden-guardrails`, `prune-agent-prose` — identifying repeated LLM actions or prose rules to turn into deterministic scripts, lints, or hooks).
- **Human-first briefings:** Never brief the owner in bare `r-...` IDs. Lead with division, project, human-readable title, and concise description; present **one prioritized decision at a time**.
- **Alert & failure intake (`triage-alerts`):** On `garden-digest` wakes or host alerts, follow `triage-alerts` (read-only investigation, zero `pkexec`) and compile a numbered Morning Brief.
- **Overnight `reboot-needed` checkpointing:** Never kill work mid-edit; drain active runs cleanly so workers commit WIP and stop before quiet reboot.

## Tier 2: Division Leaders (`ovr:<short>`)

Each configured repo group (e.g. `ovr:books`, `ovr:pd`, `ovr:se`, `ovr:ap`, `ovr:lgs`) — or standalone repo (`ovr:<repo>`) — has one standing division leader in its own dedicated Herdr workspace `ovr:<short>`.

- **Start or focus a division leader:** `agent-ops oversee <division-or-short> --focus`.
- **Remit & workspace split:** A division leader supervises all repos in its division (and child divisions, for parent divisions like `ovr:books`). Ephemeral workers live as `<repo>:<slug>` tabs inside the single shared **`ao`** workspace (never cluttering interactive `<repo>` workspaces or `ovr:<short>` desks). Run `agent-ops clean` (or let the periodic timer run it) to deterministically close finished panes in `ao` and prune stale session files.
- **Dispatching workers (one command):**
  - Single ad-hoc or standing task (no `plan.md` needed):
    ```sh
    agent-ops dispatch <repo> "<concise task brief>" --mode build|investigate|review|garden [--kind agy|codex|claude|grok]
    ```
    This opens a `<repo>:<mode>` tab in the single `ao` workspace, starts the worker with role-scoped permissions and auto folder-trust, and instructs it to file a deterministic brief via `agent-ops brief add --division <name> ...` when done or blocked.
  - Planned multi-unit batch: run `agent-ops start <length> --title "<short>" "<goal>" --plan <plan.md> --tick` from the target repo so T0 `tick` spawns and merges units automatically inside `ao`.
- **Direct surfacing + deterministic roll-up (no message spam to general `oversee`):**
  - Surface division decisions directly to the owner in `ovr:<short>`.
  - Record open decisions and blockers deterministically via:
    ```sh
    agent-ops brief add --division <name> --title "<short>" --summary "<1-2 lines>" --severity decision|blocker|info
    agent-ops brief resolve <brief-id>
    ```
  - `agent-ops garden` deterministically aggregates all open briefs into `~/.local/state/agent-ops/garden/latest.md` and per-division digests at `~/.local/state/agent-ops/garden/divisions/<name>.md`. Do **not** send unsolicited WalkyTalky chatter to general `oversee`.
- **Division gardening:** Read `~/.local/state/agent-ops/garden/divisions/<name>.md` (or run `agent-ops garden --division <name>`) and dispatch scoped gardening workers inside the division's repos for local Sprawl, docs, and build hygiene.
