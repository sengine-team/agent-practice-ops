---
kind: decision
status: proposed
date: 2026-12-09
last_verified: 2026-12-09
---

# General staff, multi-repo divisions, and standing oversight

## Agent Index

- **Kind:** decision
- **Status:** proposed
- **Read when:** designing or changing top-level `oversee`, division leaders (`oversee:<division>`), repo-to-division mapping, `garden` report roll-up, or workspace layout in Herdr.
- **Search terms:** general staff, division, oversee, standing oversight, multi-repo, garden report, briefs, Herdr workspaces, route, runs terminology.

## Context

[ADR 0003](0003-agent-hierarchy-t0-dispatcher-and-tiering.md) established the T0 dispatcher, Run policy, and role separation (`route`, `plan`, `consult`, `research`, `intake`, `build`, `review`), and `agent-ops oversee` added a singleton `oversee` desk at Herdr position #1. Three structural mismatches emerged in daily use:

1. **"Runs" is the wrong label for standing work.** Calling the top-level desk `oversee` and binding every `route` session to one `AGENT_RUNS_RUN_ID` implies all orchestration is time-bound. In practice, top-level oversight, division leadership, and `garden` health monitoring are continuous standing functions; a time-bound **run** (with a deadline and budget) is only one kind of batch a leader may launch.
2. **1-to-1 repo workspaces fragment related projects.** `route_spawn.py` hardcodes one `route` session per repository directory (`agent-ops:<repo>`). Families of related repositories (`pdomain` + `pdomain-data` + `pdomain-videos`; the `agent-practice-*` family; `local-generation-services` + character/pose pipelines) need a single leader with a remit across the group, while standalone repos still work on their own.
3. **Cross-agent message chatter into top-level `oversee` is noisy and non-deterministic.** Having every division leader push WalkyTalky messages directly into the general `oversee` agent interrupts the owner's secretary desk and couples agents through unstructured chat instead of a deterministic state file.

## Decision

Adopt a three-tier **General Staff + Divisions + Repo Workers** model where standing oversight is separated from time-bound runs, division leaders live in dedicated `oversee:<division>` workspaces, workers stay in per-repo `agent-ops:<repo>` workspaces, and cross-division roll-up flows deterministically through the `garden` general report.

### 1. Standing oversight vs. time-bound runs

- **Standing functions** (no deadline, no `AGENT_RUNS_RUN_ID` binding):
  - **General Staff (`oversee`):** Singleton Herdr workspace labeled `oversee` at sidebar position #1 (adopts an existing `oversee` workspace if already running during migration). Acts as the owner's secretary and general router: single surface for unsorted requests, cross-division triage, and reading the consolidated `garden` report.
  - **Division Leader (`oversee:<division>`):** Standing `route`/`oversee` session in its own dedicated Herdr workspace `oversee:<division>` (not pinned to index 0), launched with `AGENT_RUNS_DIVISION=<division>` and `AGENT_RUNS_MODE=route`. Holds a remit over one configured group of repositories, or over a single standalone repository (`oversee:<repo>`) when ungrouped. Can surface decisions directly to the owner in its own workspace.
  - **Garden (`agent-ops garden`):** Deterministic periodic collector that scans repos, ledgers, blocked Herdr agents, failed `systemd --user` units, nightly reviews, and open division briefs to publish the general report.
- **Time-bound batches ("runs"):** Bounded work declarations (`agent-ops start <length> ...`) with a deadline, worker cap, and optional `plan.md`. A division leader may supervise zero, one, or several active runs across its repos alongside ad-hoc single tasks.
- **CLI compatibility:** Keep the `agent-ops` executable and plugin package name for now to avoid a breaking rename across four host hook configs and `systemd` units; revisit renaming the binary only if the mismatch causes real operator confusion.

### 2. Herdr workspace layout

| Role | Workspace label | Scope | Lifecycle |
| --- | --- | --- | --- |
| General Staff (secretary / router) + cross-cutting gardeners | `oversee` (position #1) | All divisions + ungrouped / host | Standing singleton (gardeners as tabs) |
| Division Leader (`route` / `oversee`) + division gardener | `<short>:ovr` (e.g. `pd:ovr`, `ap:ovr`, `lgs:ovr`, `se:ovr`, `books:ovr`, or `<repo>:ovr`; legacy `ovr:<short>` recognized during migration) | Configured repo group (or single repo) | Standing per division (gardener as tab) |
| Ephemeral Workers (`build`, `investigate`, `review`, `consult`, `plan`, `intake`) | `<short>:ao` (per-division worker workspace, e.g. `ap:ao`, `pd:ao`, or `<repo>:ao`; tabs labeled `<repo>:<slug>`) | Single repo / unit worktree | Ephemeral; pruned deterministically by `agent-ops clean` |

Short acronyms (`short` in `[divisions.<name>]`, suffixed with `:ovr` to match `<short>:ao`) keep every division pair grouped visually in Herdr's sidebar without truncation (e.g. `pd:ovr` + `pd:ao`, `ap:ovr` + `ap:ao`). Legacy `ovr:<short>` labels remain recognized during migration, sidebar ordering, and cleanup, and are renamed in place to `<short>:ovr` on restart. Putting ephemeral automated workers into per-division `<short>:ao` workspaces (such as `ap:ao` for `agent-practice`, with `<repo>:<slug>` tab labels) groups each division's workers together without duplicating per-repo workspaces in the sidebar and leaves interactive `<repo>` workspaces untouched. `agent-ops clean` (and the periodic `agent-ops-tick.service` timer) deterministically closes unfocused finished (`done`, `exited`, `stopped`) panes and stale `idle` ephemeral worker panes (deleted worktree, ended run/dispatch, or idle past the default `10m` grace period) in `<short>:ao` (and legacy `ao` / `agent-ops:*` / `agent-runs:*` workspaces) and prunes stale ended session files. Tracked, unfocused `int:*` tabs are eligible for closure only when their agents have exited or stopped. Live interactive tabs and standing leader panes stay open.

### 3. Division configuration, prefixes, and hierarchy

Divisions are declared in `~/.config/agent-ops/config.toml` under `[divisions.<name>]`:

```toml
[divisions.books]
description = "Parent division connecting public-domain work and the book business"
cwd = "/mnt/work/projects"

[divisions.pdomain]
parent = "books"
description = "Public-domain corpus, tooling, and video pipelines"
cwd = "/mnt/work/projects/pdomain"
repo_prefixes = ["pdomain", "pd-"]
remote_prefixes = ["https://github.com/pdomain/"]

[divisions.series-engine]
parent = "books"
description = "Series Engine, Book Workbench, and book publishing tools"
cwd = "/mnt/work/projects/series-engine"
repos = ["/mnt/work/projects/book-workbench", "/mnt/work/projects/book-processor"]
repo_prefixes = ["series-engine", "se-"]
remote_prefixes = ["https://github.com/sengine-team/"]

[divisions.agent-practice]
description = "Agent Practices research, orchestration, builds, docs, sprawl, and intake"
cwd = "/mnt/work/projects/agent-practice-building"
repo_prefixes = ["agent-practice-"]
repos = ["/mnt/work/projects/agent-quota", "/mnt/work/projects/shared-devtools"]

[divisions.local-generation-services]
description = "Local image, character, and 3D generation services and pipelines"
cwd = "/mnt/work/projects/local-generation-services"
repos = [
  "/mnt/work/projects/local-generation-services",
  "/mnt/work/projects/character-pipeline",
  "/mnt/work/projects/character-face",
  "/mnt/work/projects/character-style-lab",
  "/mnt/work/projects/mpfb-extended",
  "/mnt/work/projects/pose-roundtrip",
]
```

- **Matching precedence** (most specific wins):
  1. Explicit `repos` path match (resolved path equality).
  2. Local directory name prefix match (`repo_prefixes`, longest matching prefix wins).
  3. Local path glob match (`repo_globs`).
  4. Git `origin` remote URL prefix match (`remote_prefixes`, longest matching prefix wins, read from `.git/config` without spawning git on every lookup when possible).
- **Hierarchy (`parent`):** A division may declare `parent = "<parent-division>"` (for example `pdomain` and `series-engine` under `books`). A parent division's remit encompasses its own direct repos plus its child divisions; `garden` groups child divisions under their parent heading, and `oversee:<parent>` sees open briefs across its children.
- **Standalone fallback:** Any repository not matched by a configured division resolves implicitly to a standalone division whose name is `repo.name`, `cwd` is `repo`, and `repos` is `(repo,)`.
- `agent-ops oversee` ensures the general staff `oversee` workspace at position #1.
- `agent-ops oversee <division>` ensures the standing division leader workspace `oversee:<division>` (creating or reusing it without spawning duplicates).
- `agent-ops divisions` lists configured divisions (showing parent/child hierarchy), their matched repos, and whether their `oversee:<division>` session is live.
- `agent-ops start ... --spawn-route` and T0 `agent-ops tick --wake` resolve the run's repo to its division and target `oversee:<division>` (reusing any live leader there, with fallback to a legacy `route` in `agent-ops:<repo>`).

### 4. Deterministic roll-up via `garden` (no cross-agent message spam)

Division leaders do **not** send unsolicited WalkyTalky messages to general `oversee` for routine blockers or status updates. Instead:

1. **Direct surface:** A division leader surfaces urgent or division-specific decisions directly in its own `oversee:<division>` workspace (and optional desktop notification when the owner is away).
2. **Deterministic brief store:** A division leader records open owner decisions, blockers, and status notes into `~/.local/state/agent-ops/briefs/<division>.json` via:
   - `agent-ops brief add --division <name> --title "<short>" --summary "<1-2 lines>" [--severity info|decision|blocker] [--repo <path>] [--run <id>]`
   - `agent-ops brief list [--division <name>] [--json]`
   - `agent-ops brief resolve <brief-id>`
3. **General & per-division report aggregation:** `agent-ops garden` reads all open division briefs alongside events, ledgers, Sprawl/Docs checks, blocked Herdr agents, failed `systemd` units, ad-hoc shell summaries, and nightly reviews. It writes per-division digests to `~/.local/state/agent-ops/garden/divisions/<division>.md` (also callable directly via `agent-ops garden --division <name>`) and renders the single consolidated general report to `~/.local/state/agent-ops/garden/<YYYY-MM-DD>.md` and `~/.local/state/agent-ops/garden/latest.md`.
4. **Two scopes of gardening agents:**
   - **Cross-cutting (General Staff) gardeners:** Run across all repos for horizontal concerns — specifically the **knowledge management cleanup gardener** (shared knowledge, docs lifecycle, nightly reviews) and the **determinism scanner** (`adhoc` shell summaries, `garden-guardrails`, `prune-agent-prose` — finding repeated LLM work or prose rules that should become deterministic scripts, lints, or hooks).
   - **Division gardeners:** Dispatched by each division leader (`<short>:ovr`) from `garden/divisions/<division>.md` to handle division-local Sprawl, docs, and build hygiene inside that division's repos.
5. **General `oversee` intake:** General `oversee` reads `garden/latest.md` on startup, on owner request, or on the scheduled `agent-garden.timer` wake — giving one deterministic, noise-free picture across all divisions and cross-cutting gardeners.

### 5. Module boundaries and Sprawl charter

To avoid `may_import` cycles in `agent-practice-sprawl.toml`:

- **Division model & resolver (`agent_ops.divisions` inside `agent_ops.base` or a new small module imported by `rules`, `oversee`, `herdr_launch`, `workers`, `garden`, `cli`):** pure `Division` dataclass, TOML parser helper, and `resolve_division(repo, divisions)` — zero subprocesses.
- **Brief store (`agent_ops.briefs` inside `agent_ops.base` or its own small module):** atomic JSON store under `paths.state_dir() / "briefs"`.
- **`agent_ops.oversee`:** parameterized over `division: str | None` (`None` → general `oversee` at index 0; named → `oversee:<division>` without index-0 pin).
- **`agent_ops.herdr_launch` (`route_spawn.py`):** resolves target division and spawns/reuses `oversee:<division>`.
- **`agent_ops.garden`:** includes open briefs, groups findings by division, and writes `garden/latest.md`.

### Considered options

- **Single workspace per division holding both leader and workers (`agent-ops:<division>`):** Rejected. Mixing ephemeral worker tabs from 5–10 repos into the division leader's workspace clutters the owner's conversation surface. Keeping `oversee:<division>` dedicated to the leader and `agent-ops:<repo>` for workers preserves a clean UI.
- **Division leaders pushing WalkyTalky messages directly to general `oversee`:** Rejected. Produces asynchronous message spam and non-deterministic inbox ordering. Writing structured briefs to disk and letting `garden` deterministically assemble `garden/latest.md` is auditable, idempotent, and zero-token until read.
- **Renaming the `agent-ops` CLI and plugin immediately:** Deferred. Renaming the binary requires synchronized updates across Claude, Codex, Grok, and Antigravity hook files plus `systemd` units. Fixing the workspace labels, skill language, and standing-vs-run model delivers the architectural value immediately without migration churn.

## Consequences

- **Implementation scope in `agent-practice-ops`:**
  1. Add `divisions` config parsing (`[divisions.<name>]` in `config.toml`) and repo-to-division resolution.
  2. Add deterministic `brief` store and CLI (`agent-ops brief add|list|resolve`, `agent-ops divisions`).
  3. Generalize `agent-ops oversee [division]` (`oversee` at #1, `oversee:<division>` for divisions) and update `route_spawn.py` / `dispatch_wake.py` to target `oversee:<division>`.
  4. Update `agent-ops garden` to ingest open briefs, group findings by division, and write `garden/latest.md`.
  5. Update skills (`oversee`, `start-project-run`, `triage-alerts`, `agent-ops`) to reflect standing General Staff + Division Leaders + Repo Workers and drop the "runs" label from standing oversight.
  6. Update `~/.config/agent-ops/config.toml` with the owner's initial divisions (`pdomain`, `agent-practice`, `local-generation-services`).
- **Sprawl charter update:** Amend `agent-practice-sprawl.toml` budgets/paths if new source or test files are added, and verify with `just ci`.

## Supersedes / Superseded-by

- **Supersedes:** None (extends [ADR 0003](0003-agent-hierarchy-t0-dispatcher-and-tiering.md)).
- **Superseded-by:** None.
