---
kind: plan
status: implemented
date: 2026-12-15
last_verified: 2026-12-21
level: I1
---

# Interaction-boundary audit and wake-up / overlap remediation plan

Complete producer -> state -> wake/delivery -> consumer audit across `agent-practice-ops` following owner directives `h-20261215-1223-f570` and `h-20261215-1225-7602`, documenting **14 verified dead-ends (`GAP-01`–`GAP-14`)** and **10 verified overlaps (`OVLP-01`–`OVLP-10`)** with an Event x Channel matrix, a Single-Writer Transition Ownership Table, six PlantUML sequence diagrams with explicit shared-store lifelines, and concrete fixes.

## Agent Index

- **Kind:** plan
- **Status:** implemented
- **Level:** I1
- **Last verified:** 2026-12-21
- **Read when:** fixing `agent-garden-escalate.service` silent findings, auditing why a brief/handoff/inbox notice failed to wake a division desk or `oversee`, resolving dual-write or dual-trigger overlaps (`brief` vs `handoff` vs `inbox` vs `decisions`), or planning remediation units for `h-20261215-1223-f570` and `h-20261215-1225-7602`.
- **Search terms:** h-20261215-1223-f570, h-20261215-1225-7602, garden-escalate, wake gap, dead-end, overlap, Event x Channel matrix, single-writer transition ownership, briefs.add_brief, dirty_report, desk_hook, wake_agent, pointer, flush_pointers, notify_oversee, offload_return_collect, auto_brief_on_stop, skip-messages, decisions tick, desk-sleep, rotate nudge, pipeline race.
- **Relates to:** [Agent Ops diagrams](../diagrams/README.md), [standing handoffs](../features/standing-handoffs.md), [decision routing](../features/decision-routing.md), [desk sleep](../features/desk-sleep.md), [agent-ops message](../features/agent-ops-message.md), [offload dispatch](../features/offload-dispatch.md), [leader rotation](../features/leader-rotation.md), and [receipt-based clean](../features/receipt-based-clean.md).

## Goal

On 2026-12-15 at 05:45 EST, `agent-garden-escalate.service` wrote 861 findings (271 actionable briefs and 593 system findings in its header summary) to `~/.local/state/agent-ops/garden/escalate-agent-practice.md` and `escalation-agent-practice.json`, yet queued zero handoffs and never woke `agent-practice` (`practice:ovr`).

Under owner directive `h-20261215-1223-f570` and addendum `h-20261215-1225-7602`, this audit pairs with six validated PlantUML sequence diagrams under [`docs/diagrams/`](../diagrams/README.md) (each rendering `briefs/`, `handoffs/`, and `handoffs/inbox/` as explicit lifelines) to:

1. Map every interaction boundary in `agent-practice-ops` — systemd timers, `garden` / `garden --escalate`, briefs, handoffs, durable inbox (`wake_agent`), `agent-ops-tick.service`, `agent-ops message`, `decisions tick`, `oversee` / owner rulings, worker dispatch / pipeline / integration, `clean` / `cleanup`, and desk sleep / rotation.
2. Detect **both** missing wake-ups (**0** active wake/delivery marks = dead-end) and duplicate ownership/triggers (**2+** competing writer/trigger marks = overlap) via an **Event x Channel matrix** and a **Single-Writer Transition Ownership Table**.
3. Cite exact `file:line` evidence and provide concrete, minimal, Sprawl-compliant fixes so every actionable transition has **exactly one** authoritative writer and **exactly one** reliable wake/delivery path.

## Architecture

Every interaction boundary in `agent-practice-ops` must satisfy two invariants:

1. **Non-zero delivery (no dead-ends):** Every actionable state transition has a verified path `Producer -> Authoritative Store -> Wake/Pointer -> Consumer`.
2. **Single-writer ownership (no overlaps):** Every lifecycle transition is owned by **exactly one** authoritative artifact/writer. Secondary views (`garden/*.md`, Startup Snapshots, `decisions.json` projections, inbox pointers) must be explicitly derived/read-only or carry a single non-duplicating delivery token — never a second independent open/close lifecycle.

Auditing the live codebase reveals four systemic causes behind the 14 dead-ends and 10 overlaps:

1. **CLI-only brief wake wiring (`cli_divisions.py:163-165` vs `briefs.py:50-83`).** Only `agent-ops brief add` invokes `desk_hook.wake()`. Every internal Python caller of `briefs.add_brief()` or `briefs.auto_brief_on_stop()` bypasses wake completely (`GAP-01b`, `GAP-04`, `GAP-05`, `GAP-06`, `GAP-14`), while callers that tried to work around it created dual-write overlaps (`OVLP-01`, `OVLP-02`, `OVLP-04`).
2. **Opt-in `pointer=False` default and ad-hoc inbox namespaces (`wake.py:47,65-71,108-110`).** Six `wake_agent()` callers omit `pointer=True` or write to unpolled queues (`dispatch:<did>`, `session:<holder>`, `agent:<name>`) (`GAP-07`), while omitting `division=` splits division queues into `agent:<name>` vs `<divname>` (`OVLP-09`).
3. **Dual-lifecycle mirroring across shared stores (`briefs/`, `handoffs/`, `handoffs/inbox/`, `decisions.json`).** Dirty checkouts create both a `blocker` brief and a queued handoff (`OVLP-01`); `message oversee` creates both an inbox entry and an `info` brief (`OVLP-02`); `decision` briefs wake the division via `cli_divisions`, copy into `decisions.json`, wake `oversee`, and can spawn `h-<bid>-review-gate` back to the division (`OVLP-03`); and `handoff deliver` mirrors every `handoffs/<divname>.json` item as a separate `handoffs/inbox/<divname>.json` record requiring separate `ack` and `done` (`OVLP-05`).
4. **Overlapping periodic timers and uncoordinated side effects.** `tick-schedule`, `clean`, and all three `garden` timers all run `check_stale(escalate=True)` (`OVLP-07`, `OVLP-08`); `agent-ops-tick.service`, `agent-oversee-rotate.service`, and `agent-ops-desk-sleep.service` all manage desk sleep/rotation (`OVLP-06`, `GAP-13`); and `agent-ops pipeline` dispatches build workers without a merge hold while `tick-dispatches` simultaneously merges `gate: pass` worktrees (`OVLP-10`).

### Companion Sequence Diagrams (Explicit Shared-Store Lifelines)

Every sequence diagram renders `briefs/<divname>.json`, `handoffs/<divname>.json`, and `handoffs/inbox/ & pointers/` as explicit separate lifelines, coloring **dead-ends in red** (`#C62828` / `[GAP-XX]`) and **overlaps in orange** (`#E65100` / `[OVLP-XX]`):

| Diagram | Boundaries covered | Highlighted defects |
| --- | --- | --- |
| [`seq-garden-escalate.puml`](../diagrams/seq-garden-escalate.puml) | `agent-garden-escalate`, `agent-garden`, `agent-garden-refresh` -> `garden.py` / `garden_escalate.py` / `garden_guardrails.py` -> `practice:ovr` & `oversee` | GAP-01, GAP-02, GAP-03, OVLP-08 |
| [`seq-briefs-to-desks.puml`](../diagrams/seq-briefs-to-desks.puml) | `agent-ops brief add` CLI vs direct `briefs.add_brief()`, `offload_return_collect.relay_briefs()`, `auto_brief_on_stop()`, `dirty_report`, `deliver_oversee` | GAP-04, GAP-05, GAP-06, OVLP-01, OVLP-02 |
| [`seq-handoffs-inbox-tick.puml`](../diagrams/seq-handoffs-inbox-tick.puml) | `agent-ops-tick.service`, `handoffs_deliver`, `wake_agent`, `desk_handoffs`, `flush_pointers`, `agent-ops message` & `message_stale` | GAP-07, GAP-08, GAP-09, OVLP-05, OVLP-07, OVLP-09 |
| [`seq-decisions-oversee-owner.puml`](../diagrams/seq-decisions-oversee-owner.puml) | Herdr dialogs & decision briefs -> `decisions tick` -> `decisions.json` -> `oversee` -> Owner -> Division Lead | GAP-10, GAP-11, GAP-12, OVLP-03 |
| [`seq-workers-clean-desks.puml`](../diagrams/seq-workers-clean-desks.puml) | Dispatch admission/queue, worker Stop hook, `tick-dispatches`, `pipeline`, `clean` / `cleanup` / `dirty_report`, `desks sleep`, `oversee --rotate` | GAP-05, GAP-06, GAP-07, GAP-13, GAP-14, OVLP-01, OVLP-04, OVLP-06, OVLP-10 |
| [`seq-overlaps-shared-stores.puml`](../diagrams/seq-overlaps-shared-stores.puml) | Consolidated cross-boundary map of all shared-store duplicate writes, duplicate triggers, and competing consumers | OVLP-01 through OVLP-10 |

## Tech Stack

Python (`>=3.13`, `uv`, `ruff`, `basedpyright`, `pytest`), Bash (`scripts/install.bash`, `shellcheck`, `shfmt`), systemd user services and timers (`plugin/systemd/*.service`, `*.timer`), Herdr CLI, PlantUML (`1.2026.9` + `diagram-check`), Agent Practice Docs, and Agent Practice Sprawl.

## Global Constraints

- **No raw PTY bypasses on `oversee` or busy panes:** Every fix that wakes a desk must route through `desk_hook.wake()` (for sleeping desks) and `wake.wake_agent(..., opts=WakeOptions(..., pointer=True))` + `flush_pointers()` / `desk_handoffs._flush_oversee()`, preserving idle-composer, focus, `interactive_ready`, and `inbox_cutover` fences.
- **Enforce single-writer transition ownership before turning on new wakes:** Fixing GAP-04 (`briefs.add_brief()` waking desks) **must** land together with the OVLP-01 (`dirty_report`), OVLP-02 (`deliver_oversee`), OVLP-03 (`decisions tick`), and OVLP-04 (`tick-dispatches`) single-writer deduplication fixes so resolving dead-ends does not amplify double-wakes.
- **No wake storms or duplicate alerts:** Periodic producers must carry deterministic idempotency keys (per pass window, brief ID, or dispatch ID) and respect `division_pause.paused()`.
- **Preserve Sprawl module boundaries and budgets:** `briefs.py` lives in `agent_ops.divisions`, which already has `may_import = [..., "agent_ops.desk_hook"]` (`agent-practice-sprawl.toml:265`). Any module budget raise requires measured lines and a lead/expert Sprawl grant before implementation lands.
- **Test in disposable state before live reinstall:** Verify all wake/overlap/timer changes in pytest and disposable Herdr/state fixtures (`just ci`) before refreshing live systemd links (`./install.sh --systemd`).

## Event x Channel Matrix

Legend for channel cells:
- **`W`** = active state write or lifecycle trigger (counts toward active ownership/wake score)
- **`D`** = explicitly derived / read-only projection (does not count as a competing owner)
- **`!`** = broken / gated / unpolled write (writes bytes to a store with no reliable consumer wake)
- **`—`** = untouched

Rule (`h-20261215-1225-7602`):
- **0 active wake/delivery marks** on an actionable event = **DEAD-END**
- **2+ `W` ownership/trigger marks** on the same event (excluding `D`) = **OVERLAP**

| Event | `briefs/` | `handoffs/` | `inbox/` | `pointers/` | `decisions` | `messages` | `garden/*.md` | `PTY / Walky` | Active Wake Marks | Competing Owner Writes | Diagnosis |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| `garden --escalate` pass 1 | — | — | — | — | — | — | `W` | — | **0** | 1 | **DEAD-END** (`GAP-01a`) |
| `garden --escalate` pass 2 (L2) | `W` | — | — | — | — | — | `W` | — | **0** | 1 | **DEAD-END** (`GAP-01b`, `GAP-04`) |
| `garden --escalate` pass 3+ (L3 `eligible[0]`) | `W` | — | — | — | `D` (if fail) | — | `W` | — | **0** | 1 | **DEAD-END** (`GAP-01b/d`, `GAP-10`) |
| `garden --escalate` pass 3+ (`eligible[1:]`) | — | — | — | — | — | — | `W` | — | **0** | 0 | **DEAD-END** (`GAP-01c`) |
| Daily `garden --notify --wake` -> `oversee` | — | — | `!` | — | — | — | `W` | `!` (opt-in) | **0*** | 1 | **DEAD-END** (`GAP-02a`, `GAP-09a`) |
| Daily `garden` per-division digest | — | — | — | — | — | — | `W` | — | **0** | 1 | **DEAD-END** (`GAP-02b`) |
| 30m `garden-refresh` (`comms:`, failed unit) | — | — | — | — | — | — | `W` | — | **0** | 1 | **DEAD-END** (`GAP-03`, `OVLP-08`) |
| Local worker `agent-ops brief add` (non-info / `--run`) | `W` | — | `D` (notice) | `W` | — | — | `D` | `W` | **1** | 1 | CLEAN (except `decision` -> `OVLP-03`) |
| Local worker `agent-ops brief add --severity decision` | `W` | `W` (if gate) | `W` (lead + ovr) | `W` | `W` | — | `D` | `W` | **2+** | **3** | **OVERLAP** (`OVLP-03`) + **DEAD-END** (`GAP-10b`) |
| Internal `briefs.add_brief()` (Codex fail, queue fail, stalled order, stale msg, fallback, expired pane) | `W` | — | — | — | — | — | `D` | — | **0** | 1 | **DEAD-END** (`GAP-04`, `GAP-14`) |
| Remote offload worker brief (`investigate`/`review`/`decision`/blocked/wrong-base) | `W` | — | — | — | — | — | `D` | — | **0** | 1 | **DEAD-END** (`GAP-05`) |
| Local build integration conflict / deferral (`tick-dispatches`) | `W` | — | `W` | `W` | — | — | `D` (2x) | `W` | **1 (2 w/ GAP-04)** | **2** | **OVERLAP** (`OVLP-04`) |
| Build dispatch landing (`pipeline` vs `tick-dispatches`) | `D` | — | `W` | `W` | — | — | — | `W` | **1** | **2** | **OVERLAP** (`OVLP-10`) |
| Silent worker Stop (`auto_brief_on_stop`) | `W` | — | — | — | — | — | `D` | — | **0** | 1 | **DEAD-END** (`GAP-06`) |
| `dirty_report` (dirty closed pane / kept worktree) | `W` | `W` | `D` (deliver) | `W` | — | — | `D` | `W` | **1 (2 w/ GAP-04)** | **2** | **OVERLAP** (`OVLP-01`) |
| Scheduled `handoff add` -> `handoff deliver` | — | `W` | `W` (mirror) | `W` | — | — | `D` | `W` | **1** | **2** | **OVERLAP** (`OVLP-05`) |
| `agent-ops message oversee` (followup) | `W` | — | `W` | — | — | `W` | `D` | `!` (opt-in) | **0*** | **2** | **OVERLAP** (`OVLP-02`) + **DEAD-END** (`GAP-09a`) |
| `agent-ops message <worker>` held (`idle-only`) | `W` (on esc) | — | `W` (on esc) | — | — | `W` | `D` | `!` (Walky fb) | **0 (deliver_held)** | **3 timers** | **DEAD-END** (`GAP-08`) + **OVERLAP** (`OVLP-07`) |
| `rotate._nudge()` & `route_spawn` reuse | — | — | `!` | — | — | — | — | — | **0** | 1 | **DEAD-END** (`GAP-07`, `GAP-13b`) |
| `clean_hold.send_nudge()`, `dispatch_worker` prompt-wait, `fleet._tell()`, `spawn.resume` | — | — | `!` (dead q) | — | — | — | — | — | **0** | 1 | **DEAD-END** (`GAP-07`) |
| `wake_agent(..., division=None)` on desk agent | — | — | `W` (`agent:*`) | `W` (`agent:*`) | — | — | `D` | — | **0** | **2** | **OVERLAP** (`OVLP-09`) |
| Herdr dialog -> `decisions tick` -> Owner -> Lead | `D` | `W` | `W` | `W` | `W` | — | `D` | `!` (opt-in) | **0*** | 1 | **DEAD-END** (`GAP-10`, `GAP-11`, `GAP-12`) |
| Standing desk idle sleep (`desks sleep` vs `oversee --rotate`) | — | — | `W` / `!` | `W` / — | — | — | — | `W` / — | **1 / 0** | **3 timers** | **OVERLAP** (`OVLP-06`) + **DEAD-END** (`GAP-13`) |

*\*`0*` denotes events whose delivery to `oversee` is zero by default (`Config.oversee_inbox_pointer = False` in `config.py:114`) and active only on hosts that manually opted in via `[oversee] inbox_pointer = true`.*

## Single-Writer Transition Ownership Table

Each lifecycle transition below specifies its **broken current state** (0 writers/wakes or 2+ competing writers) and the **target single-writer contract** (exactly one authoritative artifact and one wake/delivery mechanism):

| Lifecycle transition | Current writers / triggers (audit finding) | Target single authoritative artifact | Allowed derived / read-only views | Target wake / delivery contract |
| --- | --- | --- | --- | --- |
| **Recurring garden escalation (L2/L3)** | `garden/escalate-*.md` + `escalation-*.json` + unnotified `briefs/` + dropped `eligible[1:]` (`GAP-01`) | `escalation-<divname>.json` (pass ledger) + **one** per-window handoff in `handoffs/<divname>.json` for L2/L3 summary | `garden/escalate-<divname>.md` (read-only detail), Startup Snapshot pointer | `handoffs_deliver` wakes desk via `inbox/` + `.pointer`; remove redundant L2 `info` brief |
| **Daily garden morning digest -> `oversee`** | `garden/latest.md` + unpointed `inbox/oversee.json` (`GAP-02`) | `garden/YYYY-MM-DD.md` (`latest.md` symlink/copy) | `garden/divisions/<divname>.md` | Single daily `inbox/oversee.json` notice flushed by `wake=True`; optional daily division notice for new non-brief findings |
| **Worker result / operational blocker -> division lead** | CLI `brief add` wakes; 10+ internal `briefs.add_brief()`, `relay_briefs()`, `auto_brief_on_stop()` silent (`GAP-04`, `GAP-05`, `GAP-06`, `GAP-14`) | `briefs/<divname>.json` (`Brief` record) | `garden/*.md`, Startup Snapshot | `briefs.add_brief()` itself triggers `desk_hook.wake()` once on new non-info / worker-result briefs (deduped by brief ID; supports `oversee`) |
| **Dirty checkout / unmerged worktree report** | `dirty_report.py` writes **both** `handoffs/<divname>.json` AND `blocker` in `briefs/<divname>.json` (`OVLP-01`) | **One** `blocker` brief in `briefs/<divname>.json` (with `run_id="clean:dirty-<scope>"`) — OR one handoff only, never both | `garden/*.md` (reads open blocker brief) | Rely solely on `briefs.add_brief()` wake (after GAP-04); remove duplicate `_queue_handoff()` so `brief resolve` is the single closure |
| **Build dispatch integration outcome / conflict** | `dispatch_worktree_merge/target` writes `blocker` brief AND `cmd_tick_dispatches` calls `notify_outcomes()` (`OVLP-04`) | `dispatch-worktrees.json` (`status`) + `briefs/<divname>.json` (on conflict/defer) | `garden/*.md` (`scan_conflicts` reads `dispatch-worktrees.json`; suppress duplicate brief finding) | On conflict/defer: `briefs.add_brief()` wakes once; on clean merge: `notify_outcomes()` sends one `inbox/` notice (no double wake) |
| **Build -> Review -> Land (`pipeline` vs `tick-dispatches`)** | Both `pipeline_git.fast_forward_land()` and `tick-dispatches` (`integrate_completed()`) race on `dispatch-worktrees.json` (`OVLP-10`) | `dispatch-worktrees.json` guarded by `merge_holds.json` (`hold_reason="pipeline review"`) | `pipeline` stdout/JSON | `pipeline.py` sets `hold_reason` at build dispatch and releases/lands under `dispatch_lock`; `tick-dispatches` skips held records |
| **Message to `oversee` (followup)** | `message_deliver.deliver_oversee()` writes **both** `inbox/oversee.json` AND `info` brief in `briefs/oversee.json` (`OVLP-02`) | `handoffs/inbox/oversee.json` (single durable receipt) | `messages/*.json` receipt points to `wake_id` | Flush via `_flush_oversee()`; drop duplicate `briefs.add_brief()` write |
| **Held `idle-only` message retry & escalation** | `handoff deliver --skip-messages` skips `deliver_held()` (`GAP-08`); `tick-schedule` + `clean` + `garden` all mutate `messages/*.json` (`OVLP-07`) | `messages/<id>.json` mutated **only** by one tick step (`message_stale.check_stale` / `deliver_held`) | `garden/*.md` & `clean` read-only (`escalate=False`) | Single tick step retries via `deliver_idle()` (`direct_idle=True`) and advances at most one escalation step per timeout interval |
| **Queued division handoff lifecycle** | `handoffs/<divname>.json` mirrored as 2nd record in `handoffs/inbox/<divname>.json` requiring separate `ack` + `done` (`OVLP-05`) | `handoffs/<divname>.json` (authoritative handoff record) | `pointers/<divname>.pointer` (ephemeral wake signal only) | `handoff done <id>` auto-acks any linked inbox delivery notice (or consolidate queue + inbox receipt state under one ID so `done` closes both) |
| **Division decision brief -> Owner ruling -> Closure** | `briefs/` + `decisions.json` + `handoffs/h-<id>-review-gate` + `inbox/` all write/close (`OVLP-03`, `GAP-10`) | `briefs/<divname>.json` for division-level briefs; `decisions.json` **only** once escalated/qualified to owner tier | `decisions.json` read-only view of open decision briefs until `qualify` | Division wake comes solely from `briefs.add_brief()` (no `h-<id>-review-gate` duplicate); `oversee` gets one `_REVIEW_NOTE` regardless of `pending`; `decisions close`/`answer` is sole closer once qualified |
| **Standing desk sleep & rotation** | 3 timers (`agent-ops-tick`, `agent-oversee-rotate`, `agent-ops-desk-sleep`) + 2 sleep implementations + silent `rotate._nudge()` (`OVLP-06`, `GAP-07`, `GAP-13`) | `desks/<agent>.json` owned by `agent-ops-desk-sleep.service` (sleep); `oversee-sessions.json` owned by `oversee --rotate` (rotation only) | `agent-ops desks` status | Remove legacy `sleep` branch from `rotate_policy.py:52`; retire redundant `agent-oversee-rotate.timer` or remove `--rotate` from `tick`; wire `--desk-sleep-timer` in `install.bash`; fix `rotate._nudge()` to use `pointer=True` + flush |
| **Garden upkeep (`garden_prune`)** | All 3 garden timers (`garden-escalate`, `garden-refresh`, `agent-garden`) mutate archives (`OVLP-08`) | Daily `agent-garden.service` (or `agent-ops-cleanup.service`) owns `garden_prune` | `garden-refresh` and `garden-escalate` pass `prune=False` (read-only) | Keeps 30m refresh and 2h escalate pure read/escalate passes with zero archive/escalation side effects |
| **Worker nudge / deferred brief / drain notice** | 4 callers write dead queues `dispatch:<did>`, `session:<holder>`, `agent:<name>` with `pointer=False` (`GAP-07`) | `messages/<id>.json` (`delivery="idle-only"`) targeting real Herdr agent/pane ID | None (no orphan `inbox/dispatch:*` or `inbox/session:*` files) | Single `message_delivery.send(..., SendOptions("idle-only"))` path retries cleanly when worker pane is idle |

## Complete Dead-End Inventory (`GAP-01` – `GAP-14`)

| ID | Priority | Boundary | Dead-end / missing link | Primary source citation |
| --- | --- | --- | --- | --- |
| **GAP-01** | P0 | `agent-garden-escalate` -> `agent-practice` | `garden --since 2h --escalate agent-practice` writes `escalate-agent-practice.md` and `escalation-agent-practice.json`, queues **zero handoffs**, never wakes `practice:ovr`, drops `eligible[1:]` at Level 3, and targets `agent-practice-ops` for cross-division findings | `plugin/systemd/agent-garden-escalate.service:7`; `garden_cli.py:42-56`; `garden_escalate.py:27-108`; `garden_guardrails.py:55-89`; `prompt_snapshot.py:91` |
| **GAP-02** | P0 | `agent-garden.service` -> `oversee` & divisions | `garden_host.notify_oversee()` ignores `wake=True` and `run`, sets no pointer/flush (requires `[oversee] inbox_pointer=true`, default `False`), and per-division digests (`garden/divisions/*.md`) never notify division leads | `plugin/systemd/agent-garden.service:7`; `garden.py:209-246`; `garden_host.py:129-132`; `config.py:114` |
| **GAP-03** | P2 | `agent-garden-refresh.service` -> `oversee` / divisions | Passive 30m refresh writes `latest.md` / `divisions/*.md`; `comms:` stale-pointer/unacked-inbox findings, failed systemd units, and stale blockers stay in markdown only | `plugin/systemd/agent-garden-refresh.service:7`; `garden.py:91-102,158-216`; `garden_comms.py:52-65` |
| **GAP-04** | P0 | Internal Python `briefs.add_brief()` -> division desks | 10+ internal producers call `briefs.add_brief()` directly, bypassing `cli_divisions.cmd_brief_add()`'s `desk_hook.wake()` and `wake_notice()` | `briefs.py:50-83`; `cli_divisions.py:159-165`; `codex_hook_incidents_scan.py:46`; `dispatch_queue.py:88`; `dispatch_queue_store.py:33`; `handoff_reminders.py:38`; `message_stale.py:127`; `codex_fallback.py:125`; `clean_wait.py:91`; `message_composer.py:105` |
| **GAP-05** | P0 | Offload remote workers -> `tick-dispatches` -> division desks | `offload_return_collect.relay_briefs()` and `offload_return_git._wrong_base()` file relayed briefs via `briefs.add_brief()` without calling `notify_outcomes()` or `desk_hook.wake()` | `offload_return_collect.py:54-56,144-152`; `offload_return_git.py:147-158`; `cli_parallel.py:772-779` |
| **GAP-06** | P1 | Worker `Stop` hook / `stop_held.recheck()` -> division desks | `briefs.auto_brief_on_stop()` writes an `info` notice directly to `briefs/<divname>.json` with zero `desk_hook.wake()` or inbox pointer | `briefs.py:117-147`; `stop_defer.py:78`; `stop_held.py:132` |
| **GAP-07** | P0 | Silent `wake_agent()` callers (`pointer=False` / dead queues) | Six callers omit `pointer=True`: `rotate._nudge()`, `route_spawn.spawn_route()`, `clean_hold.send_nudge()` (`dispatch:<did>`, bogus `worker-<did>`), `dispatch_worker.dispatch_brief()` (`dispatch:<did>`), `fleet._tell()` (`session:<holder>`), `spawn.resume(verify=False)` (`agent:<name>`) | `wake.py:47,108-110`; `rotate.py:103-116`; `route_spawn.py:173-178`; `clean_hold.py:56-69`; `dispatch_worker.py:175-182`; `fleet.py:293-301`; `spawn.py:659-661` |
| **GAP-08** | P1 | `agent-ops-tick.service` -> held `agent-ops message` receipts | `agent-ops-tick.service:7` passes `--skip-messages` to `handoff deliver`, bypassing `message_stale.deliver_held()` (`direct_idle=True` + clean expiry) | `plugin/systemd/agent-ops-tick.service:7`; `message_cli.py:139-141`; `message_stale.py:32-98`; `message_delivery.py:133-141`; `message_deliver.py:116-117` |
| **GAP-09** | P1 | `oversee` inbox & Startup Snapshot visibility | `config.py:114` defaults `oversee_inbox_pointer = False`; `division_status_store.py:46,85` reads only `handoffs/*.json`, omitting `handoffs/inbox/*.json` from Startup Snapshots and `divisions --report` | `config.py:114,230`; `desk_handoffs.py:69-112`; `division_status_store.py:43-91`; `prompt_snapshot.py:89,103` |
| **GAP-10** | P1 | `decisions tick` -> brief-sourced decisions | `decision_routes.py:84` skips division review for `source == "brief" and purpose == "review"`; `decision_queue.py:136-144` suppresses `_REVIEW_NOTE` whenever any other question is active | `decision_routes.py:77-86`; `decision_queue.py:136-144`; `decision_briefs.py:109-120` |
| **GAP-11** | P2 | `decisions tick` -> `oversee` immediate wake | `decision_queue._notify()` queues into `inbox/oversee.json` without flushing `_flush_oversee()` | `decision_queue.py:83-100`; `plugin/systemd/agent-ops-tick.service:7` |
| **GAP-12** | P1 | `decisions tick` Herdr scan timeout | `0.75s` Herdr timeout drops `_observe()`, `recover()`, `stale()`, and `_notify()` for the entire tick when Herdr is busy | `decision_queue.py:119-145` |
| **GAP-13** | P2 | `agent-ops-desk-sleep` installer wiring & rotation nudge | `agent-ops-desk-sleep.{service,timer}` is not wired into `scripts/install.bash`; `rotate._nudge()` omits pointer flush | `plugin/systemd/agent-ops-desk-sleep.service`; `scripts/install.bash:162-176,452-461`; `rotate.py:103-120`; `desk_close.py:95-102` |
| **GAP-14** | P1 | `dispatch-queue` & `clean_wait` operational briefs | Queue launch-failure / interrupted-launch / corrupt-store / long-wait briefs and 24h expired-pane briefs never wake the lead | `dispatch_queue.py:87-160`; `dispatch_queue_store.py:26-44`; `clean_wait.py:74-92` |

## Complete Overlap Inventory (`OVLP-01` – `OVLP-10`)

| ID | Priority | Competing channels / timers | Overlap defect | Exact source citation | Concrete single-writer fix |
| --- | --- | --- | --- | --- | --- |
| **OVLP-01** | P0 | `handoffs/` vs `briefs/` (`dirty_report`) | `report_dirty_items()` writes **both** a queued handoff (`_queue_handoff`) AND a `blocker` brief (`_sync_brief`) for the same dirty checkout. Closing one leaves the other open; fixing GAP-04 would double-wake the lead | `dirty_report.py:138-146` | Keep the `blocker` brief as the sole authoritative record (waking once via centralized `briefs.add_brief()`) and remove `_queue_handoff()` |
| **OVLP-02** | P1 | `handoffs/inbox/oversee.json` vs `briefs/oversee.json` (`message oversee`) | `deliver_oversee()` writes the exact same followup message into **both** `inbox/oversee.json` AND `briefs/oversee.json` (`severity="info"`), creating split ack/resolve state | `message_deliver.py:44-67` | Keep `inbox/oversee.json` as the sole record (flushed via `_flush_oversee()`) and remove the duplicate `briefs.add_brief()` call |
| **OVLP-03** | P0 | `briefs/` vs `decisions.json` vs `handoffs/` (`decision` briefs) | A CLI `decision` brief wakes the lead via `cli_divisions`, copies into `decisions.json`, wakes `oversee`, and for `review-gate`/`authorized-route` queues `h-<bid>-review-gate` back to the same lead (2nd wake). `brief resolve`, `decisions close`, and `handoff done` all compete to close it | `cli_divisions.py:159-165,207-218`; `decision_briefs.py:97-134`; `decision_routes.py:49-110` | Let `briefs/` own division-level wake (no `h-<bid>-review-gate` duplicate when brief already woke lead); make `decisions.json` a read-only projection until qualified; route closure through one path |
| **OVLP-04** | P0 | `briefs/` vs `inbox/` (`tick-dispatches` conflict/defer) | `dispatch_worktree_merge._escalate_failure()` and `dispatch_worktree_target.defer_integration()` write a `blocker` brief AND `cmd_tick_dispatches()` calls `desk_cli.notify_outcomes()` (`wake_notice()`). Once GAP-04 lands, conflicts/deferrals will double-wake the lead; `garden` also flags both `scan_conflicts` and the open blocker brief | `dispatch_worktree_merge.py:131-148`; `dispatch_worktree_target.py:121-136`; `dispatch_worktree.py:153-171`; `cli_parallel.py:752-779` | Have `_dispatch_notice()` emit `wake_notice()` only for clean merges (no brief); let `briefs.add_brief()` be the single wake for conflict/defer blockers |
| **OVLP-05** | P1 | `handoffs/<divname>.json` vs `handoffs/inbox/<divname>.json` | `handoffs_deliver` mirrors every queued handoff as a second `h-message-<sha>` record in `inbox/` and calls `desk_hook.wake()` twice (at `add_handoff` and `_wake_division`). Consumers must run both `handoff ack` and `handoff done`, causing split state and false `comms: unacked inbox >2h` / `delivered without action` alerts | `handoffs.py:78`; `handoffs_deliver.py:34,81-96`; `handoff_messages.py:35-95`; `handoffs_cli.py:101-126` | Make `handoff done <id>` automatically acknowledge its linked `handoff:<id>` inbox notice (`acknowledge_receipt`), and avoid redundant `desk_hook.wake` when the desk is already awake |
| **OVLP-06** | P1 | `agent-ops-tick` (2m) vs `agent-oversee-rotate` (6h) vs `agent-ops-desk-sleep` (5m) | Three timers manage desk sleep/rotation; `rotate_policy.py:52` still returns legacy `"sleep"` (2h idle), calling `rotate_herdr.sleep_workspace()` without `desk_wake.record_sleep()` or `desk_idle.idle_blockers()`, overlapping with `desk_sleep.py` (20m idle); `agent-oversee-rotate.timer` duplicates `tick`'s `oversee --rotate` | `plugin/systemd/agent-ops-tick.service:7`; `plugin/systemd/agent-oversee-rotate.service:6`; `plugin/systemd/agent-ops-desk-sleep.service:7`; `rotate.py:137-140`; `rotate_policy.py:52`; `desk_sleep.py:58-75` | Remove the legacy `"sleep"` branch from `rotate_policy.py` (leave sleep exclusively to `desks sleep`), retire duplicate `oversee --rotate` from either `tick` or the 6h timer, and wire `--desk-sleep-timer` in `install.bash` |
| **OVLP-07** | P0 | `tick-schedule` + `clean` + `garden` all mutating `messages/*.json` | In a single 2m `agent-ops-tick.service` run, `tick-schedule` (`dispatch.py:286`) AND `clean --include-done` (`clean_wait.py:100`) BOTH call `check_stale(escalate=True)` seconds apart — advancing a stale receipt from `none -> retried -> leader` in one tick instead of waiting a retry window! `garden` (`garden.py:158`) mutates it a 3rd time | `plugin/systemd/agent-ops-tick.service:7`; `dispatch.py:286`; `clean_wait.py:98-100`; `garden.py:158`; `message_stale.py:32-144` | Restrict `check_stale(escalate=True)` to **one** owner step in `agent-ops-tick.service` (paired with `deliver_held`); make `clean` and `garden` read-only (`escalate=False`) |
| **OVLP-08** | P2 | `agent-garden-escalate` + `agent-garden-refresh` + `agent-garden` | All three garden timers call `garden.run_garden()`, which unconditionally runs `garden_prune.run_for_garden()` (archiving briefs/decisions/handoffs), `cleanup.run_for_pass()`, and `wake.escalate_stale_messages(escalate=True)` | `garden.py:140-158`; `plugin/systemd/agent-garden*.service` | Gate `garden_prune` behind an explicit `--prune` flag (enabled only on the daily `agent-garden.service`) and remove `escalate_stale_messages` from `garden.py` |
| **OVLP-09** | P1 | `handoffs/inbox/agent:<name>.json` vs `handoffs/inbox/<divname>.json` | `wake.queue_for(target_agent, division=None)` creates `agent:<target>` queues even when `<target>` is a configured division desk (e.g. `agent:demo-orders:ovr`), splitting messages and pointers across two inbox files for one desk | `wake.py:65-71`; `garden_comms.py:45-65` | Resolve `divisions.find_desk(target)` inside `wake.queue_for()` before falling back to `agent:<target>` so desk notices always land in `<divname>.json` |
| **OVLP-10** | P1 | `agent-ops pipeline` vs `agent-ops-tick-dispatches.service` | `pipeline.py:157-169` dispatches a build worker without `hold_reason` and waits for its `info` brief before running its review stage and `pipeline_git.fast_forward_land()`. Meanwhile `tick-dispatches` (`integrate_completed()`) runs every 2m on the same `dispatch-worktrees.json` entry and can merge + remove the worktree before review runs | `pipeline.py:157-169,305-330`; `pipeline_git.py:173-197`; `dispatch_worktree_merge.py:187-197` | Pass `hold_reason=f"pipeline:{repo}:review"` when `pipeline.py` dispatches its build worker, and release/ignore its own pipeline hold inside `fast_forward_land()` |

## Detailed Dead-End Citations (`GAP-01` – `GAP-14`)

### GAP-01 (P0): `agent-garden-escalate.service` writes 861 findings with zero handoffs and zero wakes

- **Observed failure (`h-20261215-1223-f570`):** At 05:45 EST on 2026-12-15, `agent-garden-escalate.service` ran `agent-ops garden --since 2h --escalate agent-practice`, wrote 861 findings to `~/.local/state/agent-ops/garden/escalate-agent-practice.md` and `escalation-agent-practice.json`, filed only a single Level-2 `info` brief (`b-20261215-1045-759c`), queued zero handoffs, and never woke `practice:ovr`.
- **Root causes:** (a) `plugin/systemd/agent-garden-escalate.service:7` omits `--notify`/`--wake`/`--division` and `garden_cli.py:42-43` sets `opts.output = escalate-agent-practice.md`, which `prompt_snapshot.py:91` never reads; (b) `garden_escalate.py:70,85` and `garden_guardrails.py:88` call `briefs.add_brief()` directly without `desk_hook.wake()`; (c) `garden_guardrails.py:76-89` picks only `eligible[0]` and silently drops `eligible[1:]`; (d) cross-division findings route to `_division_repo("agent-practice")` (`agent-practice-ops`).
- **Concrete fix:** Emit **one** per-pass-window handoff in `handoffs/<divname>.json` (`h-garden-esc-<divname>-<bucket>`) whenever `passes >= 2` findings exist (summarizing L2 count, L3 dispatched worker, remaining `eligible[1:]` top keys, and `escalate-<divname>.md` path), remove the redundant silent L2 `info` brief, surface `escalate-<divname>.md` in `prompt_snapshot.py`, and partition findings by owning division before guardrail dispatch.

### GAP-02 & GAP-03 (P0 / P2): `agent-garden.service` ignores `--wake`; `garden-refresh` is passive

- **Citations:** `plugin/systemd/agent-garden.service:7`; `garden.py:209-246`; `garden_host.py:129-132`; `config.py:114`; `plugin/systemd/agent-garden-refresh.service:7`.
- **Concrete fix:** Have `garden_host.notify_oversee(..., wake=True)` flush `_flush_oversee()` (when unfenced), emit daily deduplicated division inbox notices when `--notify` finds new non-brief division findings, and let `garden --escalate` (GAP-01) wake `practice:ovr` when `comms:`/`herdr:`/`systemd:` findings persist.

### GAP-04, GAP-05, GAP-06, GAP-14 (P0 / P1): Direct `briefs.add_brief()` & `auto_brief_on_stop()` bypass desk wake

- **Citations:** `briefs.py:50-83,117-147`; `cli_divisions.py:159-165`; `desk_cli.py:50-88`; `offload_return_collect.py:54-56`; `offload_return_git.py:147-158`; `stop_defer.py:78`; `stop_held.py:132`; `codex_hook_incidents_scan.py:46`; `dispatch_queue.py:88`; `dispatch_queue_store.py:33`; `handoff_reminders.py:38`; `message_stale.py:127`; `clean_wait.py:91`.
- **Concrete fix:** Move `desk_hook.wake()` into `briefs.add_brief()` for newly created non-info or worker-result briefs (paired with OVLP-01/02/04 dedupe), support `target == "oversee"` in `desk_cli._wake_for_brief()`, emit an `oversee` escalation from `handoff_reminders._brief_stalled()`, queue a `pointer=True` division wake from `auto_brief_on_stop()` / `stop_held.recheck()`, and pass offload-expiry and 24h-expired-pane notices through `notify_outcomes()`.

### GAP-07, GAP-08, GAP-09 (P0 / P1): Silent `wake_agent()` callers, `--skip-messages`, and `oversee` / Startup Snapshot blind spots

- **Citations:** `wake.py:47,65-71,108-110`; `rotate.py:103-116`; `route_spawn.py:173-178`; `clean_hold.py:56-69`; `dispatch_worker.py:175-182`; `fleet.py:293-301`; `spawn.py:659-661`; `plugin/systemd/agent-ops-tick.service:7`; `message_cli.py:139-141`; `config.py:114`; `division_status_store.py:43-91`.
- **Concrete fix:** Pass `pointer=True` + flush on `rotate._nudge()` and `route_spawn.spawn_route()`; route the 4 worker-targeted callers (`clean_hold`, `dispatch_worker`, `fleet`, `spawn.resume`) through `message_delivery.send(..., SendOptions("idle-only"))` targeting the real Herdr agent/pane ID; make `pointer=` explicit on `WakeOptions`; normalize division desk targets in `wake.queue_for()` (OVLP-09); drop `--skip-messages` from `agent-ops-tick.service` while removing duplicate `check_stale(escalate=True)` calls from `clean` and `garden` (OVLP-07); include unread `handoffs/inbox/*.json` in `division_status_store.snapshot_lists()` and flip `oversee_inbox_pointer` default to `True`.

### GAP-10, GAP-11, GAP-12, GAP-13 (P1 / P2): `decisions tick` suppression/timeout and `desk-sleep` installer wiring

- **Citations:** `decision_routes.py:77-86`; `decision_queue.py:83-145`; `plugin/systemd/agent-ops-desk-sleep.service`; `scripts/install.bash:162-176,452-461`.
- **Concrete fix:** Raise `decisions tick` Herdr timeout from `0.75s` to `3.0s`, decouple `_REVIEW_NOTE` from `pending is None`, allow brief-only `_notify()` when Herdr scan fails, flush `_flush_oversee()` from standalone `decisions tick`, and wire `--desk-sleep-timer` into `scripts/install.bash`.

## Phased Remediation Plan

### Phase 1 — P0 Single-Writer Brief Wake + `garden --escalate` + Silent `wake_agent()` + Triple-Escalation Fix

1. **Centralize brief-to-desk wake in `briefs.add_brief()` AND eliminate brief/handoff dual-writes together (fixes GAP-04, GAP-05, GAP-14a, OVLP-01, OVLP-02, OVLP-04):**
   - Move `desk_hook.wake()` into `briefs.add_brief()` (new non-info / worker-result briefs only; support `oversee` in `desk_cli._wake_for_brief()`).
   - Remove `_queue_handoff()` from `dirty_report.py` (`OVLP-01`), remove duplicate `briefs.add_brief()` from `message_deliver.deliver_oversee()` (`OVLP-02`), and emit `notify_outcomes()` in `cmd_tick_dispatches()` only for briefless clean merges (`OVLP-04`).
2. **Fix `garden --escalate` wake & L3 `eligible[1:]` drop (fixes GAP-01):** Queue one deduplicated handoff per 2h pass window for `passes >= 2`, summarize `eligible[1:]` instead of dropping them, link `escalate-<divname>.md` in `prompt_snapshot.py`, and remove redundant silent L2 `info` briefs.
3. **Fix all 6 silent `wake_agent()` callers & split inbox namespaces (fixes GAP-07, OVLP-09):** Fix `rotate._nudge()` and `route_spawn`, move the 4 worker callers to `message_delivery.send(delivery="idle-only")` with real Herdr agent/pane IDs, and normalize desk names in `wake.queue_for()`.
4. **Fix `message_stale` single-owner escalation & `deliver_held` on tick (fixes OVLP-07, GAP-08):** Keep `check_stale(escalate=True)` + `deliver_held()` in one `agent-ops-tick.service` step; switch `clean` and `garden` to read-only (`escalate=False`).
5. **Fix `garden_host.notify_oversee(..., wake=True)` (fixes GAP-02):** Flush `_flush_oversee()` when `wake=True` and emit daily deduplicated per-division notices for new non-brief division findings.

### Phase 2 — P1 Decision Lifecycle, Pipeline Hold, Stop Wake & Snapshot Visibility

6. **Unify `decision` brief ownership & harden `decisions tick` (fixes OVLP-03, GAP-10, GAP-12):** Stop emitting duplicate `h-<bid>-review-gate` handoffs when the brief already woke the division, raise Herdr timeout `0.75s -> 3.0s`, decouple `_REVIEW_NOTE` from `pending is None`, and allow brief-only notify when Herdr scan fails.
7. **Auto-ack linked inbox notices on `handoff done` (fixes OVLP-05).**
8. **Add `hold_reason` to `agent-ops pipeline` build dispatches (fixes OVLP-10).**
9. **Include `handoffs/inbox/*.json` in Startup Snapshots and flip `oversee_inbox_pointer` default to `True` (fixes GAP-09).**
10. **Wire `stop_defer` / `auto_brief_on_stop()` wake (fixes GAP-06) and `clean_wait.report_expired()` / offload-expiry notices (fixes GAP-05 remainder & GAP-14b).**

### Phase 3 — P2 Timer Consolidation & Installer Parity

11. **Retire legacy 2h sleep in `rotate_policy.py`, deduplicate `oversee --rotate` timers, and add `--desk-sleep-timer` to `scripts/install.bash` (fixes OVLP-06, GAP-13).**
12. **Gate `garden_prune` behind `--prune` on daily `agent-garden.service` only (fixes OVLP-08), flush `oversee` pointer from standalone `decisions tick` (fixes GAP-11), and add stale-pointer retry diagnostics (fixes GAP-03).**

## Complexity budget

| Item | Budget | Planned | Over by | Reason |
| --- | ---: | ---: | ---: | --- |
| New modules or packages | 0 | 0 | 0 | Every remediation fits inside existing `agent_ops.*` modules (`divisions`, `garden`, `wake`, `handoffs`, `message`, `decisions`, `desks`, `leader_lifecycle`, `pipeline`) and `scripts/install.bash`. |
| New external services or daemons | 0 | 0 | 0 | Consolidates and trims existing user systemd timers rather than adding new services. |
| New protocols or wire formats | 0 | 0 | 0 | Reuses existing JSON stores (`briefs/`, `handoffs/`, `handoffs/inbox/`, `pointers/`, `decisions.json`, `messages/`), Herdr CLI, and `peer-ssh`. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | Moves wake wiring directly into existing `briefs.add_brief()`, `desk_hook`, `wake`, and `message_delivery` paths and removes duplicate writes. |
| New lines, estimated | 600 | 450 | 0 | Net growth is bounded by deletions of duplicate writes (`dirty_report` handoff, `deliver_oversee` brief, legacy `rotate_policy` sleep) offset by focused wake/overlap regression tests; per-module Sprawl budgets govern measured sizes at build time. |

## Library search

Not needed: every fix reuses Python standard-library `json`, `pathlib`, and `hashlib` together with Agent Ops's existing `desk_hook`, `briefs`, `handoffs`, `wake`, `message_delivery`, `merge_holds`, and systemd/Bash installer helpers.

